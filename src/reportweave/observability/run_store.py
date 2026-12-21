"""应用层只允许按经认证的调用者与运行 ID 同时查询。"""

from typing import Protocol

from reportweave.agent.runtime.events import EventSink, RunEvent


class RunStore(EventSink, Protocol):
    def load(self, caller_id: str, run_id: str) -> tuple[RunEvent, ...]: ...
