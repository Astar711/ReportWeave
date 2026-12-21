from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from reportweave.agent.context.budget import ContextBudget
from reportweave.agent.runtime.events import InMemoryEventSink
from reportweave.agent.runtime.guards import CancellationToken, GuardPolicy, current_control
from reportweave.agent.runtime.loop import run_agent
from reportweave.agent.runtime.state import RunContext
from reportweave.domain.report_scope import ReportScope, ScopedReport


def request(key, query="营收", **args):
    params = {"stock_code": "000858", "report_year": 2024, "query": query, **args}
    return AIMessage(content="", tool_calls=[dict(id=key, name="search_report_content", args=params)])


def execute(responses, service, token=None, **policy):
    context = RunContext(caller_id="u", index_version_id="idx", allowed_document_version_ids={"doc"},
                         max_model_calls=8, max_tool_calls=6, timeout_seconds=10)
    model = Mock()
    model.bind_tools.return_value.invoke.side_effect = responses
    sink = InMemoryEventSink()
    result = run_agent("问题", model=model, context=context,
                     budget=ContextBudget(context_window=8192, reserved_output=512, safety_margin=128),
                     counter=Mock(is_estimated=True, count_request=Mock(return_value=100)),
                       scope=ReportScope("idx", (ScopedReport("000858", 2024, "doc"),)),
                       policy=GuardPolicy(**policy), cancellation=token, event_sink=sink,
                       search_service=service)
    assert sink.events[-1].status == result.state.status
    return result, sink.events


DONE = AIMessage(content="完成")


@pytest.mark.parametrize("error", [TimeoutError(), ConnectionResetError()])
def test_transient_retry_one_receipt(error):
    service = Mock(side_effect=[error, []])
    result, events = execute([request("q"), DONE], service, backoff_seconds=0)
    assert result.state.status == "completed"
    assert result.state.search_attempts == service.call_count == 2
    assert result.state.tool_calls == 1
    assert [m.tool_call_id for m in result.messages if isinstance(m, ToolMessage)] == ["q"]
    assert len(events[4].attempts) == 2 and events[4].attempts[-1] == "ok"


@pytest.mark.parametrize("args,count", [({"stock_code": "600519"}, 0), ({"limit": 99}, 0), ({}, 1)])
def test_do_not_retry_invalid_forbidden_or_empty(args, count):
    service = Mock(return_value=[])
    result, _ = execute([request("q", **args), DONE], service)
    assert result.state.search_attempts == service.call_count == count


def test_nontransient_error():
    service = Mock(side_effect=ValueError("private"))
    result, events = execute([request("q"), DONE], service)
    assert result.state.search_attempts == 1 and events[4].attempts == ("failed",)
    assert "private" not in repr(events)


def test_retry_cap():
    service = Mock(side_effect=TimeoutError())
    result, events = execute([request("q"), DONE], service, max_search_attempts=3, backoff_seconds=0)
    assert result.state.search_attempts == 3
    assert events[4].attempts == ("timeout",) * 3
    assert events[4].status == "timeout"


def test_cancel_before_start():
    token = CancellationToken()
    token.cancel()
    result, _ = execute([DONE], Mock(), token)
    assert result.state.status == "cancelled" and result.state.model_calls == 0


def test_cancel_during_backoff(monkeypatch):
    token = CancellationToken()
    monkeypatch.setattr(token, "wait", lambda delay: token.cancel())
    service = Mock(side_effect=TimeoutError())
    result, _ = execute([request("q"), DONE], service, token)
    assert result.state.status == "cancelled"
    assert result.state.model_calls == service.call_count == 1


def test_cancel_in_search_stops_batch():
    token = CancellationToken()
    seen = []

    def search(**kwargs):
        seen.append(current_control.get())
        token.cancel()
        return []

    batch = AIMessage(content="", tool_calls=request("a").tool_calls + request("b").tool_calls)
    result, _ = execute([batch, DONE], search, token)
    assert len(seen) == 1 and seen[0].token is token
    assert 0 < seen[0].remaining() <= 10
    assert current_control.get() is None
    assert result.state.status == "cancelled" and result.state.model_calls == 1


def test_attempt_timeout_and_total_deadline(monkeypatch):
    now = Mock(return_value=0)
    monkeypatch.setattr("reportweave.agent.runtime.guards.monotonic", now)

    def slow(**kwargs):
        now.return_value += 6
        return []

    result, events = execute([request("q"), DONE], slow, attempt_timeout=5, backoff_seconds=0)
    assert result.state.status == "timed_out"
    assert result.state.search_attempts == 2 and result.state.model_calls == 1
    assert events[4].attempts == ("timeout", "timed_out")


def test_same_request_warn_then_stop():
    service = Mock(return_value=[])
    result, _ = execute([request("a"), request("b", " 营收 ", limit=5), request("c"), request("d")], service)
    assert result.state.status == "failed" and "重复" in result.state.stop_reason
    assert service.call_count == 2
    assert "repeated_call" in result.messages[-2].content


def test_changed_query_allowed_after_warning():
    service = Mock(return_value=[])
    result, _ = execute([request("a"), request("b"), request("c"), request("d", "利润表"), DONE], service)
    assert result.state.status == "completed" and service.call_count == 3


def test_same_batch_warnings_allow_model_to_respond():
    service = Mock(return_value=[])
    batch = AIMessage(content="", tool_calls=[request(str(n)).tool_calls[0] for n in range(4)])
    result, _ = execute([batch, DONE], service)
    assert result.state.status == "completed"
    assert result.state.tool_calls == 4 and service.call_count == 2
    assert len([m for m in result.messages if isinstance(m, ToolMessage)]) == 4


def test_result_change_resets_repeat_count():
    service = Mock(side_effect=[[], TimeoutError(), []])
    result, _ = execute([request("a"), request("b"), request("c"), DONE], service,
                        max_search_attempts=1)
    assert result.state.status == "completed" and service.call_count == 3


def test_repair_budget_is_per_run():
    from reportweave.agent.runtime.guards import RunGuards, RunStopped

    context = RunContext(caller_id="u", index_version_id="i", allowed_document_version_ids=set(),
                         max_model_calls=5, max_tool_calls=2, timeout_seconds=10)
    guards = RunGuards(context, GuardPolicy(max_repairs=1), CancellationToken())
    guards.before_repair(("first",))
    with pytest.raises(RunStopped, match="补查次数"):
        guards.before_repair(("second",))
