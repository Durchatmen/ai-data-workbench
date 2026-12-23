import os
from typing import Annotated

from fastapi import APIRouter, Body, Query, Request, Response

from app.api.v1.schemas.requests import AuditRequest, Filters, ReanalysisRequest, RecoveryRequest
from app.core.common import WorkbenchError, now, timestamp
from app.repositories.SQLite import queries
from app.repositories.SQLite.database import connect
from app.services import audit, execution, seed

router = APIRouter(prefix="/api/v1")


@router.get("/health")
def health():
    return {"status": "ok", "model_mode": os.getenv("LLM_MODE", "mock").lower()}


@router.post("/seed/load")
def load_seed(request: Request):
    return {"counts": seed.import_seed(request.app.state.db_path, request.app.state.seed_path)}


@router.get("/overview")
def get_overview(request: Request, filters: Annotated[Filters, Query()]):
    with connect(request.app.state.db_path) as db:
        return audit.overview(db, filters.model_dump(mode="json", exclude_none=True))


@router.get("/tasks")
def get_tasks(request: Request, filters: Annotated[Filters, Query()]):
    with connect(request.app.state.db_path) as db:
        selected = queries.tasks(db, filters.model_dump(mode="json", exclude_none=True))
        keys = [task["task_key"] for task in selected]
        attempts, results = (queries.grouped(db, keys, kind) for kind in ("attempts", "results"))
        as_of = now()
        items = []
        for row in selected:
            key = row["task_key"]
            history = attempts[key]
            latest = queries.public_attempt(history[-1]) if history else None
            # 最新尝试可能失败，当前有效版本仍可作为报表和详情的依据。
            valid = queries.current_result(results[key], as_of)
            items.append({
                **queries.public_row(row), "latest_attempt": latest, "attempt_count": len(history),
                "has_valid_result": valid is not None,
                "brand_mentioned": queries.public_result(valid)["output"]["brand_mentioned"] if valid else None,
            })
        return {"items": items}


@router.get("/tasks/{task_key}")
def get_task(request: Request, task_key: str):
    with connect(request.app.state.db_path) as db:
        task = queries.task(db, task_key)
        history = queries.grouped(db, [task_key], "attempts")[task_key]
        results = queries.grouped(db, [task_key], "results")[task_key]
        valid = queries.current_result(results, now())
        # 同时返回最新可用采集和结果引用的采集，避免用新原文解释旧结论。
        return {
            "task": queries.public_row(task),
            "latest_attempt": queries.public_attempt(history[-1]) if history else None,
            "attempts": [queries.public_attempt(row) for row in reversed(history)],
            "capture": queries.capture(db, task_key),
            "current_result": queries.public_result(valid) if valid else None,
            "result_capture": queries.capture(db, task_key, valid["capture_id"]) if valid else None,
            "results": [queries.public_result(row) for row in reversed(results)],
        }


@router.get("/attempts/{attempt_id}")
def get_attempt(request: Request, attempt_id: str):
    with connect(request.app.state.db_path) as db:
        row = db.execute("SELECT * FROM task_attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
        if not row:
            raise WorkbenchError("RESOURCE_NOT_FOUND", "未找到该执行尝试。", status=404)
        # 查询已失败的尝试仍是成功读取，执行错误由尝试的 state 和 error 字段表达。
        result = db.execute("SELECT result_id FROM analysis_results WHERE attempt_id = ?", (attempt_id,)).fetchone()
        return {**queries.public_attempt(dict(row)), "result_id": result["result_id"] if result else None}


@router.post("/tasks/{task_key}/reanalyze", status_code=202)
def reanalyze(request: Request, response: Response, task_key: str, body: ReanalysisRequest | None = Body(None)):
    response.status_code, result = execution.submit(
        request.app.state.db_path, task_key, capture_id=body.capture_id if body else None
    )
    return result


@router.post("/tasks/{task_key}/recover", status_code=202, responses={200: {"description": "Already resolved"}})
def recover(request: Request, response: Response, task_key: str, body: RecoveryRequest):
    response.status_code, result = execution.submit(request.app.state.db_path, task_key, finding_id=body.finding_id)
    return result


@router.post("/audits", status_code=201)
def run_audit(request: Request, body: AuditRequest):
    return audit.run(
        request.app.state.db_path,
        body.model_dump(mode="json", exclude={"as_of"}, exclude_none=True),
        timestamp(body.as_of),
    )


@router.get("/audits/{audit_id}")
def get_audit(request: Request, audit_id: str):
    with connect(request.app.state.db_path) as db:
        return audit.read(db, audit_id)
