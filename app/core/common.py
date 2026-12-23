from datetime import UTC, datetime, timedelta, timezone
import json
from pathlib import Path
import os
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
BUSINESS_ZONE = timezone(timedelta(hours=8))


class WorkbenchError(Exception):
    def __init__(self, code: str, message: str, *, status: int = 409, **details):
        super().__init__(message)
        self.status = status
        self.error = {"code": code, "message": message}
        if details:
            self.error["details"] = details


def timestamp(value: datetime | str) -> str:
    # 无偏移的种子和业务截止时间按北京时间解释，入库统一使用可排序的 UTC 格式。
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=BUSINESS_ZONE)
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def now() -> str:
    return timestamp(datetime.now(UTC))


def uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex}"


def encode(value) -> str:
    # 使用稳定的键顺序序列化，便于判断同一源记录是否被重复加载。
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def db_path() -> Path:
    return Path(os.getenv("WORKBENCH_DB", str(ROOT / ".runtime" / "workbench.sqlite3")))
