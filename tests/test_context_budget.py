from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import ValidationError

from reportweave.agent.context.budget import (
    ContextBudget, ContextOverflowError, TiktokenCounter, measure_budget,
)
from reportweave.agent.tools.registry import build_report_tools
from reportweave.domain.report_scope import ReportScope


BUDGET = ContextBudget(context_window=8192, reserved_output=2048, safety_margin=256)


def fixed_counter(tokens):
    counter = Mock(is_estimated=False)
    counter.count_request.return_value = tokens
    return counter


@pytest.mark.parametrize("usage,left,over", [(0, 5888, 0), (5887, 1, 0), (5888, 0, 0), (5889, 0, 1)])
def test_exact_boundary(usage, left, over):
    report = measure_budget([], budget=BUDGET, counter=fixed_counter(usage))
    assert report.max_input_tokens == 5888
    assert (report.remaining_tokens, report.overflow_tokens) == (left, over)
    assert not report.is_estimated
    if over:
        with pytest.raises(ContextOverflowError, match="1 Token"):
            report.require_fit()
    else:
        report.require_fit()


@pytest.mark.parametrize("changes", [
    {"context_window": 2304}, {"reserved_output": 0}, {"safety_margin": -1},
    {"input_limit": 256}, {"context_window": True}, {"input_limit": "4096"},
])
def test_bad_config(changes):
    with pytest.raises(ValidationError):
        ContextBudget(**(BUDGET.model_dump() | changes))


def test_separate_input_limit():
    config = ContextBudget(**(BUDGET.model_dump() | {"input_limit": 4096}))
    assert config.max_input_tokens == 3840


def test_growth_is_advisory_and_not_counted_twice():
    report = measure_budget([], budget=BUDGET, counter=fixed_counter(5800), expected_growth=100)
    assert report.projected_overflow_tokens == 12
    assert report.remaining_tokens == 88
    report.require_fit()
    actual = measure_budget([], budget=BUDGET, counter=fixed_counter(5900))
    assert actual.projected_overflow_tokens == actual.overflow_tokens == 12


@pytest.mark.parametrize("value", [-1, True, 0.5])
def test_invalid_counter_output_and_forecast(value):
    with pytest.raises(ValidationError):
        measure_budget([], budget=BUDGET, counter=fixed_counter(value))
    with pytest.raises(ValidationError):
        measure_budget([], budget=BUDGET, counter=fixed_counter(0), expected_growth=value)


def test_tools_and_history_passed_once():
    messages = [HumanMessage(content="年报")]
    tools = build_report_tools(ReportScope("idx", ()), Mock())
    counter = fixed_counter(600)
    report = measure_budget(messages, tools=tools, counter=counter, budget=BUDGET)
    counter.count_request.assert_called_once_with(messages, tools)
    assert report.remaining_tokens == 5288


def test_reference_counter_counts_protocol_and_tool_schema():
    counter = TiktokenCounter()
    tools = build_report_tools(ReportScope("idx", ()), Mock())
    history = [SystemMessage(content="核实来源"), HumanMessage(content="查询营收")]
    query = AIMessage(content="", tool_calls=[dict(
        name="search_report_content", id="q1", args={"query": "营业收入", "stock_code": "000858",
                                                     "report_year": 2024},
    )])
    receipt = ToolMessage(content="未命中", tool_call_id="q1")
    assert counter.count_request(history, tools) > counter.count_request(history, [])
    assert counter.count_request([query], []) > counter.count_request([AIMessage(content="")], [])
    history.extend([query, receipt])
    original = [m.model_dump() for m in history]
    report = measure_budget(history, budget=BUDGET, tools=tools, counter=counter)
    assert report.is_estimated and report.used_tokens > counter.count_request(history[:-1], tools)
    assert [m.model_dump() for m in history] == original


def test_chinese_table_overflow_and_special_text():
    text = "营业收入 | 2024年度 | 123,456.78 元\n" * 1000 + "<|endoftext|>"
    messages = [HumanMessage(content=text)]
    report = measure_budget(messages, budget=BUDGET, counter=TiktokenCounter())
    with pytest.raises(ContextOverflowError):
        report.require_fit()
    assert messages[0].content == text
