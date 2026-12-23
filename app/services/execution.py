import logging
import os
from pathlib import Path
from threading import Event, Thread

from app.core.common import WorkbenchError, encode, now, uid
from app.repositories.SQLite.database import connect
from app.repositories.SQLite import queries
from app.services import analysis, audit

logger = logging.getLogger(__name__)


def submit(path: Path, key: str, *, capture_id: str | None = None, finding_id: str | None = None) -> tuple[int, dict]:
    # 恢复资格检查、活动尝试复用和入队共用写事务，避免并发请求基于同一旧状态分别入队。
    with connect(path, write=True) as db:
        queries.task(db, key)
        as_of = now()
        if finding_id:
            row = db.execute("SELECT * FROM audit_findings WHERE finding_id = ?", (finding_id,)).fetchone()
            if row is None or (row["task_key"] is not None and row["task_key"] != key):
                raise WorkbenchError("RESOURCE_NOT_FOUND", "该巡检发现与任务不匹配。", status=404)
            decision = audit.resolution(db, dict(row), as_of)
            if decision["status"] == "review_only":
                raise WorkbenchError("FINDING_REVIEW_ONLY", "此巡检发现可查看证据。", finding_id=finding_id)
            # 旧发现已经补偿时，返回先前的成功记录。用户可以另行发起重新解析。
            if decision["status"] == "already_resolved":
                return 200, {"task_key": key, **decision}

        if capture_id and not queries.capture(db, key, capture_id, usable=False):
            raise WorkbenchError("RESOURCE_NOT_FOUND", "该采集记录与任务不匹配。", status=404)
        if active := audit.active_attempt(db, key):
            return 202, {
                "task_key": key, "attempt_id": active["attempt_id"], "status": "reused",
                "state": active["state"], "action": active["action"],
            }
        capture = queries.capture(db, key, capture_id)
        has_fixture = finding_id and db.execute("""
            SELECT 1 FROM recovery_fixtures WHERE task_key = ? AND length(trim(raw_answer)) > 0
        """, (key,)).fetchone()
        if not capture and not has_fixture:
            message = "该任务缺少可用原文和离线补采输入。" if finding_id else "该任务缺少可用原文。"
            raise WorkbenchError("RECOVERY_INPUT_UNAVAILABLE", message)
        identifier, action = uid("ATT"), ("recover" if finding_id else "reanalyze")
        # 受理时保存当前尝试和有效版本，供审批对照恢复前后的记录。
        previous = db.execute("""
            SELECT attempt_id, state FROM task_attempts WHERE task_key = ? ORDER BY queued_at DESC LIMIT 1
        """, (key,)).fetchone()
        version = queries.current_result(queries.grouped(db, [key], "results")[key], as_of)
        before = {
            "latest_attempt": dict(previous) if previous else None,
            "valid_result_id": version["result_id"] if version else None,
        }
        model_mode = os.getenv("LLM_MODE", "mock").lower()
        db.execute("""
            INSERT INTO task_attempts (
                attempt_id, task_key, origin, action, state, queued_at, capture_id, finding_id,
                model_mode, before_state
            ) VALUES (?, ?, 'runtime', ?, 'queued', ?, ?, ?, ?, ?)
        """, (identifier, key, action, as_of, capture["capture_id"] if capture else None, finding_id,
              model_mode, encode(before)))
        return 202, {"task_key": key, "attempt_id": identifier, "status": "queued", "state": "queued", "action": action}


def mark_interrupted(path: Path) -> None:
    # 单实例重启后，先前运行中的尝试需要人工重试。已排队任务仍由执行器认领。
    with connect(path, write=True) as db:
        db.execute("""
            UPDATE task_attempts
            SET state = 'failed', stage = 'execution', finished_at = ?,
                error_code = 'WORKER_INTERRUPTED', error_message = '执行因服务中断而停止，可以人工重试。'
            WHERE origin = 'runtime' AND state = 'running'
        """, (now(),))


def claim(path: Path) -> dict | None:
    # 在一次写事务里选择并认领队首。种子数据中的 queued / running 只供巡检查询。
    with connect(path, write=True) as db:
        row = db.execute("""
            SELECT * FROM task_attempts
            WHERE origin = 'runtime' AND state = 'queued' ORDER BY queued_at, attempt_id LIMIT 1
        """).fetchone()
        if not row:
            return None
        stage = "analysis" if row["capture_id"] else "collection"
        db.execute("""
            UPDATE task_attempts SET state = 'running', stage = ?, started_at = ? WHERE attempt_id = ?
        """, (stage, now(), row["attempt_id"]))
        return dict(row)


def resolve_capture(path: Path, attempt: dict) -> tuple[dict, dict]:
    key = attempt["task_key"]
    with connect(path) as db:
        task = queries.task(db, key)
        if attempt["capture_id"]:
            capture = queries.capture(db, key, attempt["capture_id"])
            if capture:
                return capture, task
            raise WorkbenchError("COLLECTION_FAILED", "已选采集记录无法使用。")
        fixture = db.execute("SELECT * FROM recovery_fixtures WHERE task_key = ?", (key,)).fetchone()
        connector = db.execute("SELECT enabled FROM connectors WHERE platform = ?", (task["platform"],)).fetchone()
    if not fixture or not fixture["raw_answer"] or not connector or not connector["enabled"]:
        raise WorkbenchError("COLLECTION_FAILED", "该平台的离线补采输入不可用。")
    # 原文和尝试的采集关联先行落库，后续解析失败时仍可追溯和复用这份原文。
    capture_id = uid("CAP")
    with connect(path, write=True) as db:
        db.execute("""
            INSERT INTO collection_records
            (capture_id, task_key, attempt_id, raw_answer, source_url, captured_at, payload_valid)
            VALUES (?, ?, ?, ?, ?, ?, 1)
        """, (capture_id, key, attempt["attempt_id"], fixture["raw_answer"], fixture["source_url"], now()))
        db.execute("""
            UPDATE task_attempts SET capture_id = ?, stage = 'analysis' WHERE attempt_id = ?
        """, (capture_id, attempt["attempt_id"]))
        capture = queries.capture(db, key, capture_id)
    return capture, task


def fail(path: Path, attempt_id: str, stage: str, error: dict) -> None:
    with connect(path, write=True) as db:
        db.execute("""
            UPDATE task_attempts SET state = 'failed', stage = ?, finished_at = ?, error_code = ?, error_message = ?
            WHERE attempt_id = ?
        """, (stage, now(), error["code"], error["message"], attempt_id))


def execute(path: Path, attempt: dict) -> None:
    identifier = attempt["attempt_id"]
    stage = "collection" if not attempt["capture_id"] else "analysis"
    try:
        capture, task = resolve_capture(path, attempt)
        stage = "analysis"
        # 释放数据库事务后再调用模型，避免等待上游时阻塞导入和其他写操作。
        output, name = analysis.parse(attempt["model_mode"], capture, task)
        stage = "validation"
        code = analysis.validation_code(output, attempt["task_key"], capture)
        ended = now()
        # 新结果及尝试终态一起提交。校验失败的结果保留证据，生效时间为空。
        with connect(path, write=True) as db:
            version = db.execute("""
                SELECT COALESCE(MAX(result_version), 0) + 1 FROM analysis_results WHERE task_key = ?
            """, (attempt["task_key"],)).fetchone()[0]
            db.execute("""
                INSERT INTO analysis_results (
                    result_id, task_key, capture_id, attempt_id, model_mode, model_name, output_json,
                    analyzed_at, result_version, validation_code, effective_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (uid("ANA"), attempt["task_key"], capture["capture_id"], identifier, attempt["model_mode"],
                  name, encode(output), ended, version, code, None if code else ended))
            db.execute("""
                UPDATE task_attempts SET state = ?, stage = ?, finished_at = ?, error_code = ?, error_message = ?
                WHERE attempt_id = ?
            """, ("failed" if code else "completed", stage, ended, code, analysis.MESSAGES.get(code), identifier))
    except WorkbenchError as exc:
        if exc.error["code"] == "MODEL_OUTPUT_INVALID":
            stage = "validation"
        fail(path, identifier, stage, exc.error)
    except Exception:
        logger.exception("Attempt %s failed", identifier)
        fail(path, identifier, "execution", {"code": "EXECUTION_FAILED", "message": "执行遇到异常，可以重试。"})


class Runner:
    def __init__(self, path: Path):
        self.path = path
        self.stopping = Event()
        self.thread = Thread(target=self.run, name="workbench-runner", daemon=True)

    def start(self) -> None:
        mark_interrupted(self.path)
        self.thread.start()

    def stop(self) -> None:
        # 正常关闭时停止认领，并等当前尝试写入终态。
        self.stopping.set()
        self.thread.join()

    def run(self) -> None:
        while not self.stopping.wait(0.35):
            try:
                if attempt := claim(self.path):
                    execute(self.path, attempt)
            except Exception:
                logger.exception("Queue processing failed")
                self.stopping.wait(1)
