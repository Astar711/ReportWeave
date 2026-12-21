import json
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from reportweave.agent.context.budget import ContextBudget, ContextOverflowError, TiktokenCounter
from reportweave.agent.context.builder import build_context
from reportweave.agent.tools.registry import build_report_tools
from reportweave.domain.report_scope import ReportScope


class SizeCounter:
    """用确定性字符数制造精确边界，不依赖模型模板。"""

    is_estimated = True

    def count_request(self, messages, tools):
        return sum(len(m.content) + 1 for m in messages) + 10 * len(tools)


def build(messages, size=5000, **options):
    budget = ContextBudget(context_window=size + 1, reserved_output=1, safety_margin=0)
    return build_context(messages, budget=budget, counter=SizeCounter(), **options)


def request(*ids):
    return AIMessage(content="", tool_calls=[
        dict(id=key, name="search_report_content", args={"query": key}) for key in ids
    ])


def reply(key, chunk="a", version="v", text="营收100元", usage="evidence"):
    hit = dict(document_version_id=version, chunk_id=chunk, text=text, usage=usage,
               section_path=["财务报表"], table_title="利润表", unit="元", currency="人民币",
               header_cells=[dict(row_index=0, column_index=0, text="2024年", source={"pdf_page": 8})],
               sources=[dict(pdf_page=8, bbox=[0, 0, 30, 50])])
    return ToolMessage(content=json.dumps({"hits": [hit]}, ensure_ascii=False), tool_call_id=key)


def hit(message):
    return json.loads(message.content)["hits"][0]


def question():
    return [SystemMessage(content="只查年报"), HumanMessage(content="比较营收")]


def test_short_history_preserved_and_detached():
    messages = question() + [request("q"), reply("q")]
    result = build(messages)
    assert list(result.messages) == messages
    assert result.original_tokens == result.budget.used_tokens
    assert result.removed_groups == result.deduplicated_hits == 0
    result.messages[2].tool_calls[0]["args"]["query"] = "changed"
    assert messages[2].tool_calls[0]["args"]["query"] == "q"


@pytest.mark.parametrize("tail", [
    [reply("a")], [request("a")], [request("a"), reply("b")],
    [request("a", "b"), reply("a"), reply("a")],
    [request("a", "a"), reply("a"), reply("a")],
    [request("a"), reply("a"), reply("a")],
    [request("a"), reply("a").model_copy(update={"name": "list_reports"})],
])
def test_broken_protocol_rejected_even_with_room(tail):
    with pytest.raises(ValueError):
        build(question() + tail)


def test_multiple_calls_out_of_order_and_duplicate_preserves_receipt():
    messages = question() + [request("1", "2"), reply("2"), reply("1")]
    result = build(messages, size=500)
    assert result.original_tokens > 500 >= result.budget.used_tokens
    assert result.deduplicated_hits == 1
    assert [m.tool_call_id for m in result.messages[-2:]] == ["2", "1"]
    assert hit(result.messages[-1])["duplicate_of"] == {"document_version_id": "v", "chunk_id": "a"}
    first = hit(result.messages[-2])
    assert first["sources"] == [{"pdf_page": 8}]
    assert first["unit"] == "元" and first["currency"] == "人民币"
    assert first["header_cells"][0]["text"] == "2024年"
    assert first["section_path"] == ["财务报表"] and first["usage"] == "evidence"
    assert "bbox" in hit(messages[-2])["sources"][0]


@pytest.mark.parametrize("change", [{"version": "v2"}, {"text": "重述"}, {"usage": "reference_only"}])
def test_different_evidence_kept(change):
    messages = question() + [request("a"), reply("a"), request("b"), reply("b", **change)]
    result = build(messages, expected_growth=6000)
    assert result.deduplicated_hits == result.removed_groups == 0
    assert result.budget.projected_overflow_tokens > 0
    assert all("text" in hit(m) for m in result.messages if m.type == "tool")


def test_rebuild_references_after_eviction():
    messages = question() + [request("a"), reply("a"), request("b"), reply("b")]
    size = build(question() + messages[-2:], expected_growth=6000).budget.used_tokens
    result = build(messages, size)
    assert result.removed_groups == 1 and result.deduplicated_hits == 0
    assert hit(result.messages[-1])["text"] == "营收100元"


def test_pin_early_evidence_keep_latest_error_and_drop_old_empty_group():
    empty = ToolMessage(content='{"hits":[]}', tool_call_id="b")
    error = ToolMessage(content='{"code":"timeout"}', tool_call_id="c", status="error")
    messages = question() + [request("a"), reply("a"), request("b"), empty, request("c"), error]
    size = build(messages, expected_growth=6000).budget.used_tokens - 1
    result = build(messages, size, pinned_evidence={("v", "a")})
    assert [m.tool_call_id for m in result.messages if m.type == "tool"] == ["a", "c"]
    assert result.messages[-1] == error
    with pytest.raises(ContextOverflowError):
        build(messages, 80, pinned_evidence={("v", "a")})
    with pytest.raises(ValueError):
        build(messages, pinned_evidence={("v", "missing")})


def test_history_is_optional_and_removed_in_pairs():
    history = [(HumanMessage(content="旧问题"), AIMessage(content="旧回答")),
               (HumanMessage(content="新问题"), AIMessage(content="新回答"))]
    result = build(question(), history=history)
    assert result.messages[1:5] == (*history[0], *history[1])
    reduced = build(question(), result.original_tokens - 1, history=history)
    assert reduced.messages == (question()[0], *history[1], question()[1])
    assert reduced.removed_groups == 1
    with pytest.raises(ValueError):
        build(question(), history=[(history[0][0], request("q"))])


def test_required_messages_and_tools_overflow():
    tools = build_report_tools(ReportScope("idx", ()), Mock())
    messages = question()
    size = SizeCounter().count_request(messages, tools)
    assert build(messages, size, tools=tools).budget.remaining_tokens == 0
    with pytest.raises(ContextOverflowError):
        build(messages, size - 1, tools=tools)
    with pytest.raises(ContextOverflowError):
        build(messages + [request("a"), reply("a", text="金额" * 1000)], 500)


def test_real_counter_and_tool_schemas():
    tools = build_report_tools(ReportScope("idx", ()), Mock())
    messages = [HumanMessage(content="查询"), request("q"), reply("q")]
    counter = TiktokenCounter()
    result = build_context(messages, tools=tools, counter=counter,
                           budget=ContextBudget(context_window=8192, reserved_output=1024, safety_margin=256))
    assert result.budget.used_tokens == counter.count_request(result.messages, tools)


def test_feedback_group_survives_budget_pressure():
    feedback = HumanMessage(content="缺少依据", name="verification_feedback")
    messages = [HumanMessage(content="问题"), request("old"), reply("old"), AIMessage(content="候选"), feedback,
                request("new"), reply("new")]
    minimum = [messages[0], *messages[3:]]
    view = build(messages, size=SizeCounter().count_request(minimum, []))
    assert view.removed_groups == 1
    assert view.messages[:-1] == tuple(minimum[:-1])
    assert view.messages[-1].tool_call_id == "new" and hit(view.messages[-1])["text"] == "营收100元"
