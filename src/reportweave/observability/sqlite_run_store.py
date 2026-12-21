"""按运行顺序持久化脱敏事件。独立连接支持跨线程与进程重启后读取。"""

import sqlite3
from contextlib import closing
from pathlib import Path

from pydantic import TypeAdapter

from reportweave.agent.runtime.events import RunEvent

_EVENT = TypeAdapter(RunEvent)


class SQLiteRunStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS audit_runs (
                    run_id TEXT PRIMARY KEY, owner TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    run_id TEXT NOT NULL REFERENCES audit_runs(run_id),
                    sequence INTEGER NOT NULL, payload BLOB NOT NULL,
                    PRIMARY KEY (run_id, sequence)
                );
            """)

    def emit(self, event: RunEvent) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            if event.event_type == "run_started":
                if not event.caller_id or not event.caller_id.strip() or event.sequence != 1:
                    raise ValueError("运行缺少可信归属或起始序号")
                db.execute("INSERT INTO audit_runs VALUES (?, ?)", (event.run_id, event.caller_id))
            db.execute("INSERT INTO audit_events VALUES (?, ?, ?)",
                       (event.run_id, event.sequence, _EVENT.dump_json(event)))

    def load(self, caller_id: str, run_id: str) -> tuple[RunEvent, ...]:
        if not caller_id.strip() or not run_id.strip():
            raise ValueError("查询需要调用者和运行 ID")
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("""
                SELECT payload FROM audit_events JOIN audit_runs USING (run_id)
                WHERE owner = ? AND run_id = ? ORDER BY sequence
            """, (caller_id, run_id))
            return tuple(_EVENT.validate_json(payload) for (payload,) in rows)
