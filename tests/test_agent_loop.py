import json
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from reportweave.agent.context.budget import ContextBudget
from reportweave.agent.runtime.events import InMemoryEventSink
from reportweave.agent.runtime.guards import GuardPolicy
from reportweave.agent.runtime.loop import run_agent
from reportweave.agent.runtime.state import RunContext
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.chunks import Chunk

SCOPE = ReportScope("idx", (ScopedReport("000858", 2024, "doc"),))
HIT = Chunk(chunk_id="c", document_version_id="doc", kind="text", text="营业收入100元",
            sources=[{"pdf_page": 1}], usage="evidence")


def call(key, query=None):
    args = dict(stock_code="000858", report_year=2024, query=query) if query else {}
    return dict(id=key, name="search_report_content" if query else "list_reports", args=args)


def run(decide, service=None, **limits):
    model = Mock()
    model.bind_tools.return_value.invoke.side_effect = decide
    context = RunContext(caller_id="u", index_version_id="idx", allowed_document_version_ids=limits.pop("allowed_document_version_ids", {"doc"}),
                         **({"max_model_calls": 5, "max_tool_calls": 4, "timeout_seconds": 30} | limits))
    return run_agent("查询营业收入", model=model, context=context,
                     budget=ContextBudget(context_window=8192, reserved_output=512, safety_margin=128),
                     counter=Mock(is_estimated=True, count_request=Mock(return_value=100)), scope=SCOPE,
                     search_service=service or Mock(), policy=GuardPolicy(max_search_attempts=1), system_prompt="引用年报")


def test_direct_answer():
    result = run(lambda history: AIMessage(content="请指定公司"), max_tool_calls=0)
    assert result.answer == "请指定公司"
    assert (result.state.model_calls, result.state.tool_calls) == (1, 0)


def test_directory_only():
    def decide(history):
        if history[-1].type == "human":
            return AIMessage(content="", tool_calls=[call("dir")])
        assert history[-1].tool_call_id == "dir"
        return AIMessage(content=json.loads(history[-1].content)["companies"][0]["stock_code"])

    assert run(decide).answer == "000858"


@pytest.mark.parametrize("first,second,answer,count", [
    ([HIT], [], "营业收入100元", 1),
    ([], [HIT], "营业收入100元", 2),
    (TimeoutError(), [HIT], "营业收入100元", 2),
    ([], [], "证据不足", 2),
])
def test_decide_from_actual_results(first, second, answer, count):
    service = Mock(side_effect=[first, second])

    def decide(history):
        last = history[-1]
        if last.type == "human":
            return AIMessage(content="", tool_calls=[call("initial", "营收")])
        hits = json.loads(last.content).get("hits")
        if hits:
            return AIMessage(content=hits[0]["text"])
        if last.tool_call_id == "initial":
            return AIMessage(content="", tool_calls=[call("retry", "利润表 营业收入")])
        return AIMessage(content="证据不足")

    result = run(decide, service)
    assert result.answer == answer and result.state.status == "completed"
    assert result.state.tool_calls == service.call_count == count
    assert result.state.model_calls == count + 1
    if count == 2:
        assert service.call_args.kwargs["query"] == "利润表 营业收入"


def test_batch_and_unknown_tool():
    calls = [call("dir"), {**call("unknown"), "name": "unregistered"}]
    result = run([AIMessage(content="", tool_calls=calls), AIMessage(content="完成")])
    replies = [m for m in result.messages if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in replies] == ["dir", "unknown"]
    assert [(c["name"], m.tool_call_id) for c, m in result.tool_exchanges()] == [
        ("list_reports", "dir"), ("unregistered", "unknown")
    ]
    assert replies[-1].status == "error"
    assert result.state.tool_calls == 2


@pytest.mark.parametrize("limits", [{"max_model_calls": 1}, {"max_tool_calls": 1}])
def test_budget_prevents_partial_execution(limits):
    service = Mock()
    result = run([AIMessage(content="", tool_calls=[call("a", "营收"), call("b")])], service, **limits)
    assert result.state.status == "budget_exhausted" and result.answer is None
    assert result.state.tool_calls == 0
    service.assert_not_called()
    assert list(result.tool_exchanges()) == []


def test_duplicate_ids_rejected():
    result = run([AIMessage(content="", tool_calls=[call("a"), call("a")])])
    assert result.state.status == "failed" and result.state.tool_calls == 0


def test_wrong_scope_rejected():
    with pytest.raises(ValueError, match="授权"):
        run([], allowed_document_version_ids=set())


def test_late_answer_discarded(monkeypatch):
    clock = Mock(return_value=0)
    monkeypatch.setattr("reportweave.agent.runtime.guards.monotonic", clock)

    def late_response(history):
        clock.return_value = 31
        return AIMessage(content="迟到的结果")

    result = run(late_response)
    assert result.state.status == "timed_out" and result.answer is None


class RequestCounter:
    """每条消息和每个工具各占一个单位，便于验证精确边界。"""

    is_estimated = True

    def count_request(self, messages, tools):
        return len(messages) + len(tools)


def run_with_window(limit, responses, history=()):
    model = Mock()
    invoke = model.bind_tools.return_value.invoke
    invoke.side_effect = responses
    sink = InMemoryEventSink()
    context = RunContext(caller_id="u", index_version_id="idx", allowed_document_version_ids={"doc"},
                         max_model_calls=5, max_tool_calls=4, timeout_seconds=30)
    result = run_agent("当前问题", model=model, context=context, scope=SCOPE, search_service=Mock(return_value=[HIT]),
                       budget=ContextBudget(context_window=limit + 1, reserved_output=1, safety_margin=0),
                       counter=RequestCounter(), history=history, event_sink=sink, system_prompt="规则")
    return result, [c.args[0] for c in invoke.call_args_list], sink.events


def test_rebuild_view_preserves_original_trace_and_latest_batch():
    history = [(HumanMessage(content="旧问题"), AIMessage(content="旧答案"))]
    result, views, events = run_with_window(7, [
        AIMessage(content="", tool_calls=[call("old", "营业收入")]),
        AIMessage(content="", tool_calls=[call("a"), call("b", "净利润")]),
        AIMessage(content="完成"),
    ], history)
    assert result.answer == "完成"
    assert [m.content for m in views[0]] == ["规则", "旧问题", "旧答案", "当前问题"]
    assert [len(v) for v in views] == [4, 4, 5]
    assert [m.tool_call_id for m in views[-1][3:]] == ["a", "b"]
    assert [m.tool_call_id for m in result.messages if isinstance(m, ToolMessage)] == ["old", "a", "b"]
    assert result.messages[1].content == "当前问题" and HIT.text in result.messages[3].content
    stats = [e.context_stats for e in events if e.event_type == "model_started"]
    assert [(s.original_tokens, s.used_tokens, s.removed_groups) for s in stats] == [(6, 6, 0), (8, 6, 1), (11, 7, 2)]
    assert HIT.text not in repr(events)


@pytest.mark.parametrize("limit,expected", [(3, 0), (4, 1)])
def test_context_overflow_stops_before_model_event_and_count(limit, expected):
    result, views, events = run_with_window(limit, [AIMessage(content="", tool_calls=[call("dir")])])
    assert result.state.status == "budget_exhausted" and "上下文" in result.state.stop_reason
    assert len(views) == result.state.model_calls == expected
    assert sum(e.event_type == "model_started" for e in events) == expected
    assert events[-1].event_type == "run_finished" and result.answer is None


def test_tool_exchanges_keep_round_local_ids_and_trimmed_history():
    result, views, _ = run_with_window(6, [
        AIMessage(content="", tool_calls=[call("same")]),
        AIMessage(content="", tool_calls=[call("same", "营收")]),
        AIMessage(content="完成"),
    ])
    assert result.answer == "完成" and len(views[-1]) == 4
    assert [(c["name"], m.tool_call_id) for c, m in result.tool_exchanges()] == [
        ("list_reports", "same"), ("search_report_content", "same")
    ]


def test_repair_does_not_reset_model_budget():
    from reportweave.application.verification.contracts import VerificationResult

    model = Mock()
    model.bind_tools.return_value.invoke.return_value = AIMessage(content="待补")
    context = RunContext(caller_id="u", index_version_id="idx", allowed_document_version_ids={"doc"},
                         max_model_calls=1, max_tool_calls=1, timeout_seconds=20)
    result = run_agent("问题", model=model, context=context, scope=SCOPE, search_service=Mock(),
                       budget=ContextBudget(context_window=100, reserved_output=1, safety_margin=0),
                       counter=RequestCounter(), review=lambda _: VerificationResult.problem("missing", "缺项"))
    assert result.state.status == "budget_exhausted" and result.state.model_calls == 1
    assert result.answer is None
