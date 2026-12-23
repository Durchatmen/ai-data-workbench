from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

MIGRATIONS = Path(__file__).with_name("migrations")


@contextmanager
def connect(path: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        # 写事务先取得写锁，让读取状态和写入变更成为同一个原子操作。
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path, write=True) as db:
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY)")
        applied = {row["version"] for row in db.execute("SELECT version FROM schema_migrations")}
        for migration in sorted(MIGRATIONS.glob("*.sql")):
            if migration.stem in applied:
                continue
            # 在当前事务逐句执行 SQL，让迁移内容和版本号一起提交或回滚。
            statement = ""
            for line in migration.read_text(encoding="utf-8").splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if statement.strip():
                raise ValueError(f"Incomplete SQLite migration: {migration.name}")
            db.execute("INSERT INTO schema_migrations VALUES (?)", (migration.stem,))
