from contextlib import contextmanager
from unittest.mock import Mock

from langchain_core.messages import AIMessage

from reportweave.agent.context.budget import ContextBudget
from reportweave.agent.runtime.events import InMemoryEventSink
from reportweave.agent.runtime.loop import run_agent
from reportweave.agent.runtime.state import RunContext
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.chunks import Chunk


def run(sink, *, middleware=(), service=None, responses=None, budget=1):
    context = RunContext(caller_id="user", index_version_id="idx", allowed_document_version_ids={"doc"},
                         max_model_calls=3, max_tool_calls=budget, timeout_seconds=30)
    model = Mock()
    call = dict(name="search_report_content", id="tc1",
                args=dict(stock_code="000858", report_year=2024, query="private query"))
    model.bind_tools.return_value.invoke.side_effect = responses or [
        AIMessage(content="", tool_calls=[call]), AIMessage(content="private answer")
    ]
    return run_agent("private question", model=model, context=context,
                     budget=ContextBudget(context_window=8192, reserved_output=512, safety_margin=128),
                     counter=Mock(is_estimated=True, count_request=Mock(return_value=100)), event_sink=sink,
                     scope=ReportScope("idx", (ScopedReport("000858", 2024, "doc"),)),
                     search_service=service or Mock(return_value=[]), middleware=middleware)


def test_event_order_and_redaction():
    sink = InMemoryEventSink()
    hit = Chunk(chunk_id="c", document_version_id="doc", kind="text", text="private text",
                sources=[{"pdf_page": 1}], usage="evidence")
    result = run(sink, service=Mock(return_value=[hit]))
    events = sink.events
    assert [e.event_type for e in events] == [
        "run_started", "model_started", "model_finished", "tool_started", "tool_finished",
        "model_started", "model_finished", "run_finished",
    ]
    assert [e.sequence for e in events] == list(range(1, 9))
    assert {e.run_id for e in events} == {result.state.run_id}
    assert events[0].caller_id == "user" and events[0].index_version_id == "idx"
    assert events[2].requested_tools == ("search_report_content",)
    assert events[3].tool_call_id == events[4].tool_call_id == "tc1"
    assert events[4].evidence == (("doc", "c"),)
    assert events[-1].status == "completed" and events[-1].stop_reason == result.state.stop_reason
    assert all(e.duration_ms >= 0 for e in events if e.event_type.endswith("finished"))
    assert "private" not in repr(events)


def test_business_error_does_not_end_loop():
    sink = InMemoryEventSink()
    result = run(sink, service=Mock(side_effect=TimeoutError("secret")))
    assert sink.events[4].status == "timeout"
    assert result.state.status == "completed"
    assert "secret" not in repr(sink.events)


def test_exception_unwinds_middleware_in_reverse():
    order = []

    def make(label):
        @contextmanager
        def observe(call):
            order.append((label, call.kind, "in"))
            try:
                yield
            finally:
                order.append((label, call.kind, "out"))
        return observe

    sink = InMemoryEventSink()
    result = run(sink, middleware=(make("a"), make("b")), responses=[RuntimeError("secret")])
    assert order == [(label, kind, phase) for kind, phase in [
        ("run", "in"), ("model", "in"), ("model", "out"), ("run", "out")
    ] for label in ("ab" if phase == "in" else "ba")]
    assert sink.events[-2].status == sink.events[-1].status == result.state.status == "failed"
    assert "secret" not in repr(sink.events)


def test_sink_failure_is_isolated():
    sink = Mock()
    sink.emit.side_effect = RuntimeError("private")
    assert run(sink).answer == "private answer"


def test_no_tool_events_after_budget_rejection():
    sink = InMemoryEventSink()
    run(sink, budget=0)
    assert sink.events[-1].status == "budget_exhausted"
    assert not any(e.event_type.startswith("tool") for e in sink.events)


def test_sequence_is_per_run():
    sink = InMemoryEventSink()
    run(sink)
    run(sink)
    starts = [e for e in sink.events if e.event_type == "run_started"]
    assert starts[0].run_id != starts[1].run_id
    assert [e.sequence for e in starts] == [1, 1]


def test_verification_events_are_metadata_only():
    from reportweave.agent.runtime.events import EventRecorder

    sink = InMemoryEventSink()
    context = RunContext(caller_id="u", index_version_id="i", allowed_document_version_ids=set(),
                         max_model_calls=3, max_tool_calls=1, timeout_seconds=5)
    recorder = EventRecorder(sink, context)
    recorder.decision("r", "verification", "repair", 1)
    recorder.decision("r", "delivery", "withheld", 2)
    assert [(e.sequence, e.status) for e in sink.events] == [(1, "repair"), (2, "withheld")]
