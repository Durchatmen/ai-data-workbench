from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
import json
import os
from pathlib import Path
import sqlite3

from app.core.common import WorkbenchError, encode, now, timestamp, uid
from app.repositories.SQLite.database import connect
from app.repositories.SQLite import queries
from app.services.analysis import MESSAGES

LABELS = {
    "missing_task": "应有任务没有执行记录",
    "collection_failed": "采集失败",
    "analysis_failed": "分析失败",
    "queued_stale": "排队超时",
    "running_stale": "运行卡住",
    "duplicate_attempt": "重复投递或并行执行",
    "completed_without_result": "已完成但没有分析结果",
    "invalid_evidence": "结果或证据校验失败",
    "unsupported_citation": "引用与采集来源不一致",
    "delivery_risk": "截止前尚无有效结果",
    "delivery_late": "未在截止前提供有效结果",
    "aggregate_inconsistency": "报表快照与明细不一致",
}
REVIEW_ONLY = {"duplicate_attempt", "aggregate_inconsistency"}
DELIVERY = {"delivery_risk", "delivery_late", "missing_task"}


def state_at(attempt: dict, as_of: str) -> str:
    # 恢复历史时点可见的状态。终态发生得更晚时，按该时点是否已有明确的开始记录回推。
    if attempt["finished_at"] and attempt["finished_at"] > as_of:
        return "running" if attempt["started_at"] and attempt["started_at"] <= as_of else "queued"
    if attempt["started_at"] and attempt["started_at"] > as_of:
        return "queued"
    return attempt["state"]


def task_findings(task: dict, attempts: list[dict], results: list[dict], as_of: str) -> list[dict]:
    result = []
    key, due = task["task_key"], task["analysis_due_at"]
    # 只使用巡检基准时刻已经发生的事件。补采完成时间晚于基准时，历史发现仍会保留。
    available_attempts = [row for row in attempts if row["queued_at"] <= as_of]
    available_results = [row for row in results if row["analyzed_at"] <= as_of]
    hour = int(os.getenv("WORKBENCH_MISSING_HOUR", "9"))
    window = timestamp(datetime.combine(date.fromisoformat(task["business_date"]) + timedelta(days=1), time(hour)))
    current = queries.current_result(results, as_of)

    def add(category: str, issue_at: str | None = None, **evidence):
        result.append({
            "task_key": key, "category": category, "message": LABELS[category],
            "due_at": due, "issue_at": issue_at, "evidence": evidence,
        })

    if as_of >= window and not available_attempts:
        add("missing_task", window, window_start=window)
    if window <= as_of < due and not current:
        add("delivery_risk", as_of, as_of=as_of)
    # 交付须在截止时刻之前完成。恰好在截止时刻生效的结果不计入按期交付。
    if as_of >= due and not queries.current_result(results, due, strict=True):
        add("delivery_late", due, as_of=as_of)

    simultaneous = []
    duplicate_ids = []
    for attempt in available_attempts:
        state = state_at(attempt, as_of)
        issue = attempt["finished_at"] or attempt["started_at"] or attempt["queued_at"]
        evidence = {"attempt_id": attempt["attempt_id"], "source_code": attempt["error_code"]}
        if state in {"collection_failed", "analysis_failed", "failed"}:
            category = "collection_failed" if (state == "collection_failed" or attempt["stage"] == "collection") else "analysis_failed"
            add(category, issue, **evidence)
        if state in {"queued", "running"}:
            limit = int(os.getenv("WORKBENCH_RUNNING_MINUTES", "30") if state == "running" else os.getenv("WORKBENCH_QUEUE_MINUTES", "60"))
            # 种子可能缺少开始时间，用入队时间估算运行时长，并标记证据为估算值。
            basis = attempt["started_at"] if state == "running" else attempt["queued_at"]
            elapsed = datetime.fromisoformat(as_of) - datetime.fromisoformat(basis or attempt["queued_at"])
            if elapsed > timedelta(minutes=limit):
                add(f"{state}_stale", issue, **evidence, elapsed_minutes=int(elapsed.total_seconds() // 60),
                    estimate=state == "running" and not basis)
            if state == "running":
                simultaneous.append(attempt["attempt_id"])
        if state == "completed":
            # 运行时结果能追踪到具体尝试。种子结果缺少尝试标识，按同一业务键核对。
            has_result = any(
                row["attempt_id"] == attempt["attempt_id"] if attempt["origin"] == "runtime" else row["model_mode"] == "seed"
                for row in available_results
            )
            if not has_result:
                add("completed_without_result", issue, **evidence)
        if attempt["error_code"] in {"REPLAY_DUPLICATE", "CONCURRENT_ATTEMPT"}:
            duplicate_ids.append(attempt["attempt_id"])
    if len(simultaneous) > 1 or duplicate_ids:
        add("duplicate_attempt", attempt_ids=list(dict.fromkeys(duplicate_ids + simultaneous)))
    for row in available_results:
        code = row["validation_code"]
        if code:
            category = "unsupported_citation" if code == "CITATION_MISMATCH" else "invalid_evidence"
            add(category, row["analyzed_at"], result_id=row["result_id"], code=code, reason=MESSAGES.get(code))
    return result


def success_for(finding: dict, results: list[dict], as_of: str) -> dict | None:
    # 链接到异常发生后最早生效的结果，后续重新解析会保留这条历史补偿线索。
    threshold = finding.get("issue_at") or as_of
    return min(
        (row for row in results if row["effective_at"] and threshold <= row["effective_at"] <= as_of),
        key=lambda row: (row["effective_at"], row["result_version"], row["result_id"]),
        default=None,
    )


def metrics(tasks: list[dict], results: dict, as_of: str) -> dict:
    # 每条应有任务最多贡献一个有效结果。完成率的分母是应有数，提及率的分母是有效完成数。
    selected = [queries.current_result(results[task["task_key"]], as_of) for task in tasks]
    valid = [row for row in selected if row]
    mentioned = sum(json.loads(row["output_json"])["brand_mentioned"] for row in valid)
    return {
        "expected_tasks": len(tasks), "valid_completed": len(valid),
        "completion_rate": len(valid) / len(tasks) if tasks else None,
        "mention_rate": mentioned / len(valid) if valid else None,
    }


def active_attempt(db, key: str):
    return db.execute("""
        SELECT * FROM task_attempts
        WHERE task_key = ? AND origin = 'runtime' AND state IN ('queued', 'running')
    """, (key,)).fetchone()


def resolution(db, finding: dict, as_of: str) -> dict:
    key = finding["task_key"]
    if not key or finding["category"] in REVIEW_ONLY:
        return {"status": "review_only"}
    results = queries.grouped(db, [key], "results")[key]
    if matched := success_for(finding, results, as_of):
        return {"status": "already_resolved", "attempt_id": matched["attempt_id"], "result_id": matched["result_id"]}
    if attempt := active_attempt(db, key):
        return {"status": "in_progress", "attempt_id": attempt["attempt_id"]}
    has_input = queries.capture(db, key) or db.execute("""
        SELECT 1 FROM recovery_fixtures WHERE task_key = ? AND length(trim(raw_answer)) > 0
    """, (key,)).fetchone()
    return {"status": "recoverable" if has_input else "input_unavailable"}


def snapshot_findings(db, selected: list[dict], as_of: str) -> list[dict]:
    # 页面筛选决定检查哪些报表分组。重算仍使用完整分组和原报表的生成时刻。
    groups = {(row["brand_id"], row["platform"], row["business_date"]) for row in selected}
    findings = []
    for row in db.execute("SELECT * FROM metric_snapshots WHERE generated_at <= ? ORDER BY generated_at", (as_of,)):
        brand, platform, day = (row["brand_id"], row["platform"], row["business_date"])
        if (brand, platform, day) not in groups:
            continue
        members = queries.tasks(db, {"brand_id": brand, "platform": platform, "date_from": day, "date_to": day})
        results = queries.grouped(db, [member["task_key"] for member in members], "results")
        actual = metrics(members, results, row["generated_at"])
        if actual["mention_rate"] is not None:
            actual["mention_rate"] = round(actual["mention_rate"], 4)
        recorded = {
            "expected_tasks": row["expected_tasks"], "valid_completed": row["reported_completed"],
            "mention_rate": None if row["reported_mention_rate"] is None else round(row["reported_mention_rate"], 4),
        }
        difference = {
            key: {"reported": value, "computed": actual[key]}
            for key, value in recorded.items() if value != actual[key]
        }
        if difference:
            category = "aggregate_inconsistency"
            findings.append({
                "task_key": None, "category": category, "message": LABELS[category], "issue_at": None, "due_at": None,
                "evidence": {
                    "brand_id": brand, "platform": platform, "business_date": day, "generated_at": row["generated_at"],
                    "reported": recorded, "computed": {key: actual[key] for key in recorded}, "difference": difference,
                },
            })
    return findings


def run(path: Path, filters: dict, as_of: str) -> dict:
    audit_id = uid("AUD")
    # 拿到一致的任务视图后，在同一事务保存巡检批次和发现。
    with connect(path, write=True) as db:
        selected = queries.tasks(db, filters)
        keys = [row["task_key"] for row in selected]
        attempts = queries.grouped(db, keys, "attempts")
        results = queries.grouped(db, keys, "results")
        findings = [
            finding for task in selected
            for finding in task_findings(task, attempts[task["task_key"]], results[task["task_key"]], as_of)
        ]
        findings.extend(snapshot_findings(db, selected, as_of))
        db.execute("INSERT INTO audit_runs VALUES (?, ?, ?, ?)", (audit_id, as_of, now(), encode(filters)))
        db.executemany("""
            INSERT INTO audit_findings
            (finding_id, audit_id, task_key, category, message, evidence_json, issue_at, due_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, [
            (uid("FIND"), audit_id, row["task_key"], row["category"], row["message"],
             encode(row["evidence"]), row["issue_at"], row["due_at"])
            for row in findings
        ])
    return {"audit_id": audit_id, "as_of": as_of, "summary": dict(Counter(row["category"] for row in findings))}


def read(db, audit_id: str) -> dict:
    row = db.execute("SELECT * FROM audit_runs WHERE audit_id = ?", (audit_id,)).fetchone()
    if not row:
        raise WorkbenchError("RESOURCE_NOT_FOUND", "未找到巡检记录。", status=404)
    audit = dict(row)
    audit["filters"] = json.loads(audit.pop("filters_json"))
    # 原证据来自保存的巡检批次，恢复资格按本次读取的当前时刻计算。
    as_of = now()
    findings = []
    for row in db.execute("SELECT * FROM audit_findings WHERE audit_id = ? ORDER BY rowid", (audit_id,)):
        finding = dict(row)
        finding["evidence"] = json.loads(finding.pop("evidence_json"))
        finding["resolution"] = resolution(db, finding, as_of)
        findings.append(finding)
    audit["findings"] = findings
    audit["summary"] = dict(Counter(row["category"] for row in findings))
    return audit


def overview(db: sqlite3.Connection, filters: dict) -> dict:
    selected = queries.tasks(db, filters)
    keys = [row["task_key"] for row in selected]
    attempts, results = (queries.grouped(db, keys, kind) for kind in ("attempts", "results"))
    as_of = now()
    counts = metrics(selected, results, as_of)
    # 异常 KPI 按业务键计数。历史逾期已补偿时，原发现仍可查阅。
    counts["anomalous_tasks"] = sum(
        any(
            (finding["category"] != "delivery_late" or not queries.current_result(results[key], as_of))
            and not success_for(finding, results[key], as_of)
            for finding in task_findings(task, attempts[key], results[key], as_of)
        )
        for task in selected for key in [task["task_key"]]
    )
    groups = defaultdict(list)
    for task in selected:
        groups[task["platform"]].append(task)
    return {
        **counts,
        "comparison": [{"platform": platform, **metrics(rows, results, as_of)} for platform, rows in sorted(groups.items())],
        "filters": filters,
        "options": {
            "assets": [dict(row) for row in db.execute(
                "SELECT asset_id, asset_name, asset_type, brand_id FROM assets ORDER BY asset_type, asset_id"
            )],
            "platforms": [row["platform"] for row in db.execute("SELECT platform FROM connectors ORDER BY platform")],
            "dates": [row["business_date"] for row in db.execute("SELECT DISTINCT business_date FROM expected_tasks ORDER BY business_date")],
        },
    }
