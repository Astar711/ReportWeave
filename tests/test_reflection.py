from types import SimpleNamespace as NS
from unittest.mock import Mock
import pytest
from langchain_core.messages import AIMessage
from reportweave.application.verification.reflection import Reflection, Amend
from reportweave.agent.runtime.guards import GuardPolicy
from reportweave.domain.requirements import FactRequirement, TaskRequirements
from test_submission import configure, submit
from test_turn_execution import app, ask, request


def make_review():
    fact = FactRequirement(id="a", metric="物料", year=2025, stock_code="000858",source="材料")
    task = TaskRequirements(original_question="请核对材料和人工", facts=[fact, fact.model_copy(
        update={"id":"b","metric":"人工","source":"人工"})])
    return NS(task=task,session=NS(saved={"a":1,"b":2}),fast_path=True,
              scope=NS(reports=[NS(stock_code="000858")]),state=NS(verified={"a","b"}))


def test_edit_invalidation_and_scope():
    state = Reflection("revise")
    review = make_review()
    old = review.task
    edit = old.facts[0].model_copy(update={"metric":"材料"})
    state.revise(review, Amend(replacements=[edit],reason="原问字段"))
    assert review.task.facts == (edit, old.facts[1]) and review.task.original_question == old.original_question
    assert review.session.saved == {"b":2} and review.state.verified == {"b"}
    assert state.revisions[0][0]["a"] == old.facts[0] and not review.fast_path


@pytest.mark.parametrize("change",[dict(source="编造"),dict(id="unknown"),dict(stock_code="999999"),dict(unit="万元")])
def test_bad_edit_is_atomic(change):
    state, review = Reflection("revise"), make_review()
    old = review.task
    edit = old.facts[0].model_copy(update={"metric":"材料",**change})
    with pytest.raises(ValueError):
        state.revise(review,Amend(replacements=[edit],reason="test"))
    assert review.task is old and len(review.session.saved)==2 and not state.revisions


def test_blind_once_and_advisory_only():
    from contextlib import nullcontext
    review = make_review()
    state = Reflection("independent")
    guards = NS(check=lambda:100,policy=GuardPolicy(),attempt=nullcontext)
    model = NS(json_call=Mock(return_value='{"goals":["材料"]}'))
    for _ in range(2):
        state.independent(review, model, guards)
    model.json_call.assert_called_once()
    assert "物料" not in str(model.json_call.call_args)
    assert review.task.facts[0].metric == "物料" and state.advice.goals == ["材料"]


@pytest.mark.parametrize("mode", ["feedback","revise","independent"])
def test_repair_feedback_preserves_progress(app, mode):
    service, invoke = configure(app,"incremental")
    service.policy = GuardPolicy(delivery_mode="incremental",reflection=mode)
    invoke.side_effect = [request(), submit(bindings=[dict(id="2024",ref="E1")],adjustment="只补缺失列"),
                          submit(bindings=[dict(id="2023",ref="E1")])]
    result = ask(service,"列出两年研发费用")
    assert result.answer and result.diagnostics["submissions"][-1]["reused"]==1
    assert any("只补缺失列" in m.content for m in invoke.call_args.args[0])
    assert result.state.model_calls == 3


def test_revise_tool_then_answer(app):
    service, invoke = configure(app,"incremental")
    service.policy = GuardPolicy(delivery_mode="incremental",reflection="revise")
    service.extractor = lambda q,h: TaskRequirements(original_question=q, facts=[
        FactRequirement(id="a", metric="物料",year=2024, stock_code="000858",source=q)])
    args=dict(reason="校正",replacements=[dict(id="a", metric="研发费用",year=2024,stock_code="000858",source="研发费用")])
    invoke.side_effect = [AIMessage(content="",tool_calls=[dict(name="revise_task",id="c",args=args)]),
                          request(),submit(bindings=[dict(id="a",ref="E1")])]
    result = ask(service,"2024年研发费用")
    assert result.answer and result.delivery.facts[0].metric=="研发费用"
    assert any(e["event"]=="revision" for e in result.diagnostics["reflection"])



@pytest.mark.parametrize("notes", ["", "年份不确定", [], ["年份未指定","单位未知"]])
def test_independent_view_accepts_one_or_more_uncertainties(notes):
    from reportweave.application.verification.reflection import IndependentView
    assert IndependentView(goals=["确认期间"], uncertainty=notes).uncertainty == notes


def test_independent_view_rejects_unbounded_or_malformed_output():
    from reportweave.application.verification.reflection import IndependentView
    for notes in (["长"*2050], {"other":"text"}, [1,2]):
        with pytest.raises(ValueError):
            IndependentView(goals=["确认期间"],uncertainty=notes)
