from types import SimpleNamespace as NS
import pytest
from reportweave.agent.runtime.execution_budget import ExecutionBudget, TaskSize
from reportweave.agent.runtime.guards import GuardPolicy
from test_turn_execution import app, ask
from test_row_delivery import setup, search
from test_submission import submit
from test_budget_allocation import BUDGET


@pytest.mark.parametrize("mode", ["sized", "elastic"])
def test_execution_loop(app, mode):
    service, invoke, _ = app
    setup(service)
    service.policy = GuardPolicy(execution=mode)
    service.budget = BUDGET
    invoke.side_effect = [search("explore"), submit(bindings=[dict(id="f", ref="E1")])]
    result = ask(service, "2024年合并研发费用是多少？")
    assert result.answer and result.state.model_calls == 2
    assert result.diagnostics["execution"][1]["gained"] == 1


def budget(mode="elastic", ceiling=12):
    facts = [NS(id=str(i), stock_code="x", year=2020+i, report_year=2020+i, metric="m",
                basis=None, kind="numeric") for i in range(6)]
    review = NS(task=NS(facts=facts, answer_mode="structured", semantic_requirements=[]),
                session=NS(saved={}, hits={}))
    scope = NS(reports=facts[:4])
    guards = NS(context=NS(max_tool_calls=ceiling, max_model_calls=7),
                policy=GuardPolicy(execution=mode), tool_calls=0, model_calls=0)
    return ExecutionBudget(review, scope, guards, None), review, guards


@pytest.mark.parametrize("mode,expected", [("elastic", 9), ("sized", 6)])
def test_new_candidates_earn_bounded_credit(mode, expected):
    plan, review, guards = budget(mode, 9)
    assert plan.size.required == 4 and plan.initial == 6
    guards.model_calls, guards.tool_calls = 1, 5
    plan.update(review, {"0": []}, guards)
    assert guards.tool_limit == expected
    plan.update(review, {"0": []}, guards)
    assert not plan.events[-1]["gained"] and guards.tool_limit == expected


def test_no_progress_probe_then_stop():
    plan, review, guards = budget()
    guards.tool_calls = 4
    plan.update(review, {}, guards)
    assert plan.limit == 8 and plan.events[-1]["reason"] == "probe"
    guards.tool_calls = 5
    plan.update(review, {}, guards)
    assert plan.limit == 5 and plan.events[-1]["reason"] == "stalled"


def test_reserve_and_authority():
    plan, review, guards = budget(ceiling=3)
    assert plan.limit == 3
    guards.tool_calls = 1
    plan.meter = NS(plans=[dict(input=8000, output=1000)], tokens=140000)
    plan.update(review, {"0": []}, guards)
    assert plan.limit == 1 and plan.events[-1]["reason"] == "reserve"
    assert TaskSize(0, 2, 5, False).initial() == 5
    assert TaskSize(12, 12, 24, False).initial() == 14


def test_first_oversized_batch_is_atomic():
    plan, review, guards = budget()
    plan.update(review, {}, guards)
    messages = []
    response = NS(tool_calls=[{"id":str(i)} for i in range(7)])
    assert plan.reject_batch(response, messages, guards)
    assert len(messages) == 7 and not guards.tool_calls and all(m.status == "error" for m in messages)


def test_source_estimate_is_not_a_required_floor():
    plan, review, guards = budget()
    scope = NS(reports=[NS(stock_code="x", report_year=2020+i) for i in range(4)])
    for f in review.task.facts:
        f.report_year = None
    size = TaskSize.measure(review.task, scope)
    assert size.required == 0 and size.expected == 4
    assert TaskSize.measure(review.task, NS(reports=[])).expected == 0


def test_an_open_task_only_gets_one_weak_extension():
    plan, review, guards = budget(ceiling=16)
    review.task.answer_mode = "open"
    review.task.facts = []
    plan = ExecutionBudget(review, NS(reports=[]), guards, None)
    for number in (6, 8):
        guards.tool_calls = number
        guards.model_calls += 1
        review.session.hits[("doc", number)] = object()
        plan.update(review, {}, guards)
    assert [e["reason"] for e in plan.events] == ["probe", "hold"]
    assert plan.limit == 10


def test_execution_config_cannot_overlap_legacy_harness(monkeypatch):
    from reportweave.agent.runtime.state import configured_tool_limit
    with pytest.raises(ValueError):
        GuardPolicy(mode="guided", execution="elastic")
    monkeypatch.setenv("RW_MAX_TOOL_CALLS", "16")
    assert configured_tool_limit() == 16
    monkeypatch.setenv("RW_MAX_TOOL_CALLS", "-1")
    with pytest.raises(ValueError):
        configured_tool_limit()
