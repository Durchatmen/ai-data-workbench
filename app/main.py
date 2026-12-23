from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1.routers.workbench import router
from app.core.common import ROOT, WorkbenchError, db_path
from app.repositories.SQLite.database import initialize
from app.services.execution import Runner
from app.services.seed import SEED_PATH


def create_app(database: Path | None = None, seed_path: Path = SEED_PATH, *, run_worker: bool = True) -> FastAPI:
    # 测试注入隔离数据库和种子，可手动推进执行器来验证确定的状态转换。
    path = database if database is not None else db_path()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if os.getenv("LLM_MODE", "mock").lower() not in {"mock", "live"}:
            raise ValueError("LLM_MODE must be mock or live")
        initialize(path)
        runner = Runner(path) if run_worker else None
        if runner:
            runner.start()
        try:
            yield
        finally:
            if runner:
                runner.stop()

    application = FastAPI(title="AI 数据采集与分析工作台", lifespan=lifespan)
    application.state.db_path = path
    application.state.seed_path = seed_path
    application.include_router(router)

    @application.exception_handler(WorkbenchError)
    async def business_error(_: Request, exc: WorkbenchError):
        return JSONResponse(status_code=exc.status, content={"error": exc.error})

    @application.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={
            "error": {
                "code": "INVALID_INPUT", "message": "请求参数格式不正确，请检查筛选条件和业务时间。",
                "details": {"fields": [".".join(map(str, item["loc"])) for item in exc.errors()]},
            }
        })

    @application.exception_handler(Exception)
    async def internal_error(_: Request, __: Exception):
        return JSONResponse(status_code=500, content={
            "error": {"code": "INTERNAL_ERROR", "message": "请求处理失败，请稍后重试。"}
        })

    frontend = ROOT / "frontend" / "dist"
    if (frontend / "index.html").is_file():
        # API 路由先注册，构建后的前端由同一服务提供，浏览器无需跨域请求。
        application.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    return application


app = create_app()
