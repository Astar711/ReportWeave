"""事件只保存脱敏摘要。记录中间件负责观察，接收器负责存储。"""

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import perf_counter
from typing import Literal, Protocol

from langchain_core.messages import AIMessage, ToolMessage

from reportweave.agent.runtime.middleware import ContextStats, Invocation
from reportweave.agent.runtime.state import RunContext, RunState


@dataclass(frozen=True)
class RunEvent:
    run_id: str
    sequence: int
    timestamp: datetime
    event_type: Literal["run_started", "run_finished", "model_started", "model_finished",
                        "tool_started", "tool_finished", "verification", "repair", "delivery"]
    round_number: int | None
    tool_call_id: str | None
    tool_name: str | None
    caller_id: str | None = None
    index_version_id: str | None = None
    duration_ms: float | None = None
    status: str | None = None
    stop_reason: str | None = None
    requested_tools: tuple[str, ...] = ()
    attempts: tuple[str, ...] = ()
    context_stats: ContextStats | None = None
    evidence: tuple[tuple[str, str], ...] = ()


class EventSink(Protocol):
    def emit(self, event: RunEvent) -> None: ...


@dataclass
class InMemoryEventSink:
    events: list[RunEvent] = field(default_factory=list)

    def emit(self, event: RunEvent) -> None:
        self.events.append(event)


def _summary(call: Invocation) -> dict:
    result = call.result
    if isinstance(result, RunState):
        return dict(status=result.status, stop_reason=result.stop_reason)
    if isinstance(result, AIMessage):
        return dict(status="ok", requested_tools=tuple(c["name"] for c in result.tool_calls))
    if isinstance(result, ToolMessage):
        # 工具契约可能通过正常返回的 JSON 表达失败。
        data = json.loads(result.content)
        return dict(status=data.get("code", result.status),
                    evidence=tuple((h["document_version_id"], h["chunk_id"]) for h in data.get("hits", [])))
    return dict(status="failed")


class EventRecorder:
    """每次运行创建一个记录器。只传递白名单字段，不保存提示词、正文或原始异常。"""

    def __init__(self, sink: EventSink, context: RunContext):
        self.sink = sink
        self.context = context
        self.sequence = 0

    def _emit(self, call: Invocation, phase: str, **details) -> None:
        self._write(call.run_id, f"{call.kind}_{phase}", call.round_number, call.tool_call_id,
                    call.tool_name, **details)

    def decision(self, run_id: str, kind: Literal["verification", "repair", "delivery"],
                 status: str, round_number: int) -> None:
        self._write(run_id, kind, round_number, None, None, status=status)

    def _write(self, run_id, kind, number, call_id, name, **details) -> None:
        self.sequence += 1
        event = RunEvent(run_id, self.sequence, datetime.now(UTC), kind, number, call_id, name, **details)
        try:
            self.sink.emit(event)
        except Exception:
            logging.getLogger(__name__).warning("事件写入失败 run_id=%s sequence=%d", run_id, self.sequence)

    @contextmanager
    def __call__(self, call: Invocation) -> Iterator[None]:
        details = {}
        if call.kind == "run":
            details = dict(caller_id=self.context.caller_id, index_version_id=self.context.index_version_id)
        elif call.kind == "model":
            details = dict(context_stats=call.context_stats)
        self._emit(call, "started", **details)
        start = perf_counter()
        try:
            yield
        finally:
            duration = (perf_counter() - start) * 1000
            try:
                summary = _summary(call)
            except (ValueError, TypeError, KeyError, AttributeError):
                summary = dict(status="unknown")
            self._emit(call, "finished", duration_ms=duration, attempts=call.attempts, **summary)
