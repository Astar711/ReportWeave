"""No provider or downloads required for the budget regression tests."""
import json
from types import SimpleNamespace as NS
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from reportweave.agent.context.budget import ContextBudget, TiktokenCounter
from reportweave.agent.context.builder import build_context
from reportweave.agent.context.allocation import Allocation
from reportweave.agent.context.metering import calibrated_margin, checked
from reportweave.agent.runtime.guards import GuardPolicy, RunStopped
from reportweave.agent.runtime.spend import request_meter, current
from test_turn_execution import app, ask
from test_row_delivery import setup, search
from test_submission import submit

BUDGET = ContextBudget(context_window=32000, reserved_output=2048, safety_margin=1024)

def receipt(i, text="内容"*150):
    row = dict(ref="E1",text=text)
    return [AIMessage(content="",tool_calls=[dict(name="search_report_content",args={},id=str(i))]),
            ToolMessage(name="search_report_content",tool_call_id=str(i),
                        content=json.dumps(dict(evidence_view=[row]),ensure_ascii=False))]


def test_calibration_and_integrity():
    assert calibrated_margin([1]*20)==1024
    assert calibrated_margin([-50]*100)==128
    assert calibrated_margin([800]*100)==864
    with pytest.raises(ValueError):
        checked("tokenizer.json",b"wrong")


def test_forecast_dedup_preserves_pairs_and_conflicts():
    messages=[HumanMessage(content="研究"), *receipt(1), *receipt(2), *receipt(3,"冲突")]
    view=build_context(messages,budget=BUDGET,counter=TiktokenCounter(),expected_growth=32000,
                       aliases={"E1":("v","a")},pinned_evidence={("v","a")})
    assert view.deduplicated_hits==1 and not view.removed_groups
    assert "duplicate_of" in view.messages[4].content and "冲突" in view.messages[6].content
    assert "duplicate_of" not in messages[4].content


def test_dynamic_output_and_pressure():
    plan=Allocation("allocated",TiktokenCounter(),BUDGET)
    task=NS(facts=[],answer_mode="open",semantic_requirements=[])
    assert plan.plan(receipt(1),task,None,False).reserved_output==2048
    assert plan.forecast>0
    task.answer_mode="structured"
    assert plan.plan([],task,None,True).reserved_output==1024 and plan.forecast==0
    for used,high in [(86,True),(72,True),(64,False),(71,False)]:
        plan.record(NS(budget=NS(used_tokens=used,max_input_tokens=100)),BUDGET,None)
        assert plan.pressure==high


def test_non_agent_preflight_includes_output():
    from datetime import UTC, datetime
    budget=ContextBudget(context_window=100,reserved_output=20,safety_margin=10)
    with request_meter(GuardPolicy(mode="allocated"),TiktokenCounter(),budget):
        with pytest.raises(RunStopped):
            current.get().preflight("unknown","judge",[{"role":"user","content":"文"*200}],{},20,datetime.now(UTC))


@pytest.mark.parametrize("mode",["metered","allocated","guided"])
def test_full_decision_loop_under_budget(app,mode):
    service,invoke,_=app
    setup(service)
    service.policy=GuardPolicy(mode=mode)
    service.budget=BUDGET
    invoke.side_effect=[search("explore"),submit(bindings=[dict(id="f",ref="E1")])]
    result=ask(service,"2024年合并研发费用是多少？")
    assert result.answer and result.state.model_calls==2
    assert len(result.diagnostics["budget"])==2
    assert result.diagnostics["budget"][1]["output"]==(2048 if mode=="metered" else 1152)


def test_overflow_keeps_pinned_projected_fact_and_tool_pair():
    from reportweave.agent.context.budget import ContextOverflowError
    messages = [HumanMessage(content="问"), *receipt(1), *receipt(2,"长"*600), *receipt(3,"最新")]
    for item, ref in [(messages[4],"E2"),(messages[6],"E3")]:
        item.content = item.content.replace("E1", ref)
    counter = TiktokenCounter()
    aliases = {f"E{i}":("doc",str(i)) for i in range(1,4)}
    cap = counter.count_request(messages[:3]+messages[5:], []) + 10
    view = build_context(messages,budget=ContextBudget(context_window=cap+100,reserved_output=100,
                         safety_margin=0), counter=counter,aliases=aliases,pinned_evidence={("doc","1")})
    assert [m.tool_call_id for m in view.messages if m.type=="tool"]==["1","3"]
    with pytest.raises(ContextOverflowError):
        build_context(messages,budget=ContextBudget(context_window=cap+100,reserved_output=100,
                      safety_margin=0),counter=counter,aliases=aliases,pinned_evidence=set(aliases.values()))


def test_meter_isolated_across_stages():
    from datetime import UTC, datetime
    at=datetime.now(UTC)
    with request_meter(GuardPolicy(mode="metered",max_total_tokens=200),TiktokenCounter(),BUDGET):
        meter=current.get()
        for stage in ("extract","agent","compose","judge"):
            n=meter.preflight("unknown",stage,[dict(role="user",content="问题")],{},12,at)
            meter.charge("unknown",dict(prompt_tokens=n+2,completion_tokens=8),at)
        assert [row["error"] for row in meter.requests]==[2,2,2,2]
        assert meter.tokens==sum(x["inputs"]+x["outputs"] for x in meter.requests)
    assert current.get() is None


def test_guided_progress_uses_new_coverage_without_relaxing_hard_limits():
    from reportweave.agent.runtime.harness import RunHarness
    from reportweave.application.verification.tasks import TaskState
    from reportweave.domain.requirements import TaskRequirements
    review=NS(task=TaskRequirements(original_question="材料"),state=TaskState(),reflection=None)
    guards=NS(context=NS(max_model_calls=4,max_tool_calls=5),model_calls=2,tool_calls=2,
              policy=GuardPolicy(mode="guided"))
    harness=RunHarness(review,guards)
    harness.prepare([],guards,[],None,choices={"x":[["E1",2025,"合并"]]})
    assert (harness.models,harness.tools)==(4,5)
    guards.model_calls=3
    harness.prepare([],guards,[],None,choices={"x":[["E1",2025,"合并"]]})
    assert review.state.harness[-1]["final"] and not review.state.harness[-1]["extended"]
