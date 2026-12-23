from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import sqlite3

from app.core.common import ROOT, WorkbenchError, encode, timestamp
from app.repositories.SQLite.database import connect
from app.services.analysis import validation_code

SEED_PATH = ROOT / "data" / "seed_all.json"
OUTPUT_FIELDS = ("summary", "brand_mentioned", "recommended", "evidence_text", "citation_urls", "risk_flags")
# 顺序体现逻辑外键的导入依赖。列名来自代码内的映射，种子输入只提供参数值。
COLUMNS = {
    "connectors": ("connector_id", "platform", "collection_mode", "enabled"),
    "assets": ("asset_id", "asset_type", "asset_name", "brand_id", "tenant_id"),
    "intents": ("intent_id", "asset_id", "intent_type", "question"),
    "expected_tasks": (
        "task_key", "asset_id", "brand_id", "tenant_id", "intent_id", "platform",
        "business_date", "question", "analysis_due_at",
    ),
    "task_attempts": ("attempt_id", "task_key", "attempt_no", "state", "queued_at", "finished_at", "error_code"),
    "collection_records": ("capture_id", "task_key", "raw_answer", "source_url", "captured_at", "payload_valid"),
    "analysis_results": ("result_id", "task_key", "capture_id", "model_name", "analyzed_at", "result_version"),
    "metric_snapshots": (
        "brand_id", "platform", "business_date", "generated_at", "expected_tasks",
        "reported_completed", "reported_mention_rate",
    ),
    "recovery_fixtures": ("task_key", "raw_answer", "source_url"),
}
SNAPSHOT_KEY = ("brand_id", "platform", "business_date", "generated_at")
NULLABLE = {"finished_at", "error_code", "source_url", "raw_answer", "reported_mention_rate"}
INTEGER = {"attempt_no", "result_version", "expected_tasks", "reported_completed"}
BOOLEANS = {"enabled", "payload_valid"}
SEED_STATES = {"queued", "running", "completed", "collection_failed", "analysis_failed"}


def invalid(table: str, record, reason: str) -> WorkbenchError:
    return WorkbenchError("INVALID_INPUT", reason, status=422, collection=table, record=record)


def project(table: str, source: dict) -> dict:
    fields = {}
    for field in COLUMNS[table]:
        value = source[field]
        if (value is None or value == "") and field in NULLABLE:
            fields[field] = None
        elif field in INTEGER and type(value) is int and value >= 0:
            fields[field] = value
        elif field in BOOLEANS and type(value) is bool:
            fields[field] = int(value)
        elif field == "reported_mention_rate" and type(value) in (float, int) and 0 <= value <= 1:
            fields[field] = value
        elif field not in INTEGER | BOOLEANS | {"reported_mention_rate"} and isinstance(value, str) and value.strip():
            if field.endswith("_at"):
                value = timestamp(value)
            elif field == "business_date":
                value = date.fromisoformat(value).isoformat()
            fields[field] = value
        else:
            raise ValueError(f"字段 {field} 格式不正确")
    return fields


def referenced(db, table: str, field: str, value: str):
    row = db.execute(f"SELECT * FROM {table} WHERE {field} = ?", (value,)).fetchone()
    if row is None:
        raise ValueError(f"缺少关联记录 {table}.{field} = {value}")
    return row


def prepare(db, table: str, fields: dict, source: dict) -> None:
    if table == "assets":
        return  # The brand row can follow its products in a seed file.
    if table == "intents":
        referenced(db, "assets", "asset_id", fields["asset_id"])
    if table == "expected_tasks":
        asset = referenced(db, "assets", "asset_id", fields["asset_id"])
        intent = referenced(db, "intents", "intent_id", fields["intent_id"])
        referenced(db, "connectors", "platform", fields["platform"])
        if any(asset[name] != fields[name] for name in ("brand_id", "tenant_id")) or intent["asset_id"] != asset["asset_id"]:
            raise ValueError("任务的品牌、租户或意图与资产不一致")
        key_fields = ("asset_id", "platform", "business_date")
        due = datetime.combine(date.fromisoformat(fields["business_date"]) + timedelta(days=2), time(12))
        if fields["task_key"] != "|".join(fields[key] for key in key_fields) or fields["analysis_due_at"] != timestamp(due):
            raise ValueError("业务键或交付时限不一致")
    if table in {"task_attempts", "collection_records", "analysis_results", "recovery_fixtures"}:
        task = referenced(db, "expected_tasks", "task_key", fields["task_key"])
        if table == "collection_records" and any(source.get(name) != task[name] for name in (
            "asset_id", "platform", "business_date", "intent_id",
        )):
            raise ValueError("采集记录与预期任务不一致")
    if table == "task_attempts":
        if fields["state"] not in SEED_STATES:
            raise ValueError("种子尝试状态无效")
        fields.update(origin="seed", action="replay", model_mode="seed")
        if fields["state"].endswith("_failed"):
            fields["stage"] = fields["state"].removesuffix("_failed")
    if table == "analysis_results":
        # 允许随题的失效证据进入历史，保留校验码，只有通过校验的结果可参与统计。
        capture = db.execute("SELECT * FROM collection_records WHERE capture_id = ?", (fields["capture_id"],)).fetchone()
        output = {key: source[key] for key in OUTPUT_FIELDS if key in source}
        code = validation_code(output, fields["task_key"], capture)
        fields.update(
            model_mode="seed", output_json=encode(output), validation_code=code,
            effective_at=None if code else fields["analyzed_at"],
        )
    if table == "metric_snapshots":
        brand = referenced(db, "assets", "asset_id", fields["brand_id"])
        referenced(db, "connectors", "platform", fields["platform"])
        if brand["asset_type"] != "brand":
            raise ValueError("快照品牌关联无效")


def import_seed(path: Path, source_path: Path = SEED_PATH) -> dict:
    try:
        data = json.loads(source_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise invalid("seed", None, "无法读取种子 JSON。") from exc
    if not isinstance(data, dict):
        raise invalid("seed", None, "种子顶层应为对象。")

    counts = {}
    # 任一主键冲突或必要关联失败时，回滚本次导入的所有集合。
    with connect(path, write=True) as db:
        for table, columns in COLUMNS.items():
            if not isinstance(data.get(table), list):
                raise invalid(table, None, "缺少种子集合或集合格式不正确。")
            counts[table] = {"inserted": 0, "existing": 0}
            keys = SNAPSHOT_KEY if table == "metric_snapshots" else columns[:1]
            where = " AND ".join(f"{key} = ?" for key in keys)
            seen = set()
            for index, source in enumerate(data[table], start=1):
                try:
                    if not isinstance(source, dict):
                        raise ValueError("记录应为对象")
                    fields = project(table, source)
                    key = tuple(fields[name] for name in keys)
                    if key in seen:
                        raise ValueError("同一集合中出现重复主键")
                    seen.add(key)
                    # 以原始种子内容核对重复导入，避免覆盖后续生成的运行记录。
                    raw = encode(source)
                    prior = db.execute(f"SELECT seed_json FROM {table} WHERE {where}", key).fetchone()
                    if prior:
                        if prior["seed_json"] != raw:
                            raise WorkbenchError("SEED_CONFLICT", "种子源标识已存在且内容冲突。", collection=table, record=key)
                        counts[table]["existing"] += 1
                        continue
                    prepare(db, table, fields, source)
                    fields["seed_json"] = raw
                    names = ", ".join(fields)
                    parameters = ", ".join("?" for _ in fields)
                    db.execute(f"INSERT INTO {table} ({names}) VALUES ({parameters})", tuple(fields.values()))
                    counts[table]["inserted"] += 1
                except (KeyError, ValueError, TypeError, sqlite3.IntegrityError) as exc:
                    raise invalid(table, index, f"第 {index} 条记录无效。{exc}") from exc
            if table == "assets":
                # 资产集合写完后统一检查品牌关联，允许种子中的产品行先于品牌行。
                bad_brand = db.execute(
                    """SELECT a.asset_id FROM assets a LEFT JOIN assets b ON a.brand_id = b.asset_id
                       WHERE b.asset_id IS NULL OR b.asset_type != 'brand' OR b.tenant_id != a.tenant_id LIMIT 1"""
                ).fetchone()
                if bad_brand:
                    raise invalid(table, bad_brand["asset_id"], "资产缺少有效的同租户品牌关联。")
    return counts
