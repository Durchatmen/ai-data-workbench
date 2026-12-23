from collections import defaultdict
import json
import sqlite3

from app.core.common import WorkbenchError

FILTER_COLUMNS = {
    "brand_id": "t.brand_id", "asset_id": "t.asset_id", "platform": "t.platform",
    "date_from": "t.business_date", "date_to": "t.business_date",
}


def tasks(db: sqlite3.Connection, filters: dict) -> list[dict]:
    # 列名取自固定映射，筛选条件的值使用绑定参数。
    clauses, values = [], []
    for key, column in FILTER_COLUMNS.items():
        value = filters.get(key)
        if value is not None:
            operator = {"date_from": ">=", "date_to": "<="}.get(key, "=")
            clauses.append(f"{column} {operator} ?")
            values.append(value)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    return [dict(row) for row in db.execute(f"""
        SELECT t.*, a.asset_name, a.asset_type, b.asset_name AS brand_name, i.intent_type
        FROM expected_tasks t JOIN assets a ON a.asset_id = t.asset_id
        JOIN assets b ON b.asset_id = t.brand_id JOIN intents i ON i.intent_id = t.intent_id
        {where} ORDER BY t.business_date DESC, t.platform, a.asset_type, a.asset_id
    """, values)]


def task(db: sqlite3.Connection, key: str) -> dict:
    row = db.execute("""
        SELECT t.*, a.asset_name, a.asset_type, b.asset_name AS brand_name, i.intent_type
        FROM expected_tasks t JOIN assets a ON a.asset_id = t.asset_id
        JOIN assets b ON b.asset_id = t.brand_id JOIN intents i ON i.intent_id = t.intent_id
        WHERE t.task_key = ?
    """, (key,)).fetchone()
    if not row:
        raise WorkbenchError("RESOURCE_NOT_FOUND", "未找到该任务。", status=404)
    return dict(row)


def grouped(db: sqlite3.Connection, keys: list[str], kind: str) -> dict[str, list[dict]]:
    queries = {
        "attempts": ("task_attempts", "queued_at, COALESCE(attempt_no, 0), attempt_id"),
        "results": ("analysis_results", "analyzed_at, result_version, result_id"),
    }
    data = defaultdict(list)
    if not keys:
        return data
    table, order = queries[kind]
    placeholders = ", ".join("?" for _ in keys)
    for row in db.execute(f"SELECT * FROM {table} WHERE task_key IN ({placeholders}) ORDER BY {order}", keys):
        data[row["task_key"]].append(dict(row))
    return data


def current_result(results: list[dict], as_of: str, *, strict: bool = False) -> dict | None:
    # 生效时间为空表示未通过校验。时点相同的版本按版本号和结果 ID 稳定排序。
    available = (
        row for row in results if row["effective_at"] is not None and
        (row["effective_at"] < as_of if strict else row["effective_at"] <= as_of)
    )
    return max(available, key=lambda row: (row["effective_at"], row["result_version"], row["result_id"]), default=None)


def capture(db: sqlite3.Connection, key: str, capture_id: str | None = None, *, usable: bool = True) -> dict | None:
    clauses, values = ["task_key = ?"], [key]
    if capture_id:
        clauses.append("capture_id = ?")
        values.append(capture_id)
    if usable:
        clauses.extend(["payload_valid = 1", "length(trim(raw_answer)) > 0"])
    row = db.execute(f"""
        SELECT * FROM collection_records WHERE {" AND ".join(clauses)}
        ORDER BY captured_at DESC, capture_id DESC LIMIT 1
    """, values).fetchone()
    return public_row(dict(row)) if row else None


def public_row(row: dict) -> dict:
    # 导入比较所用的整行原始 JSON 留在持久化层。
    return {key: value for key, value in row.items() if key != "seed_json"}


def public_attempt(row: dict) -> dict:
    item = public_row(row)
    item["error"] = (
        {"code": row["error_code"], "message": row["error_message"] or row["error_code"]}
        if row["error_code"] else None
    )
    item["before_state"] = json.loads(row["before_state"]) if row["before_state"] else None
    if item["state"] in {"completed", "failed", "collection_failed", "analysis_failed"}:
        item["after_state"] = {"state": item["state"], "finished_at": item["finished_at"]}
    return item


def public_result(row: dict) -> dict:
    item = public_row(row)
    item["output"] = json.loads(item.pop("output_json"))
    return item
