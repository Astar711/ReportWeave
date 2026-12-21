from datetime import UTC, datetime

from reportweave.agent.runtime.events import RunEvent
from reportweave.observability.sqlite_run_store import SQLiteRunStore


def test_owner_and_restart(tmp_path):
    path = tmp_path / "trace.db"
    store = SQLiteRunStore(path)
    event = RunEvent("r", 1, datetime.now(UTC), "run_started", None, None, None, caller_id="a")
    store.emit(event)
    other = SQLiteRunStore(path)
    assert other.load("a", "r") == (event,)
    assert not other.load("b", "r") and not other.load("a", "other")
