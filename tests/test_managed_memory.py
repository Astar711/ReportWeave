"""Formal session policy, without external model calls."""
import json
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage

from reportweave.agent.context.budget import ContextBudget
from reportweave.agent.context.builder import build_context
from reportweave.agent.memory.managed import ManagedHistory
from reportweave.agent.memory.session import SessionTurn, TurnMemory
from reportweave.application.verification.llm import make_extractor
from reportweave.infrastructure.memory_vectors import SessionVectors


def turn(i, quote="", **kw):
    return SessionTurn(run_id=str(i), question=f"{quote}查数据{i}", answer="已交付",
                       document_version_ids={"v"}, index_version_id="idx",
                       memory=TurnMemory(number=i, quote=quote, **kw))


def policy(rows, question="追问", allowed=None):
    return ManagedHistory(rows, rows if allowed is None else allowed, lambda q: "[1,0]",
                          lambda rows, v: ["3","4","5","1","2"], question)


def test_separate_core_budget_and_gate():
    rows = [turn(1,"甲"),turn(2,"乙"), *[turn(i) for i in range(3,7)]]
    view = policy(rows)
    history = view.select(False)
    inputs = []

    def call(stage, prompt, payload):
        inputs.append(json.loads(payload))
        return '{"answer_mode":"open","memory_edit":true}'

    task = make_extractor(call)("追问", history)
    assert len(inputs) == 1 and len(inputs[0]["history"]) == 6
    assert [t.name for t in view.tools(False)] == ["search_conversation_history"]
    assert view.tools(task.memory_edit)[-1].name == "edit_core_memory"
    assert len(view.select(True)) == 2


def test_ordinary_request_does_not_enable_edit():
    task = make_extractor(lambda *_: '{"answer_mode":"open"}')("查营收", ())
    assert not policy([]).tools(task.memory_edit)


def test_retired_source_and_permissions():
    rows = [turn(1,"甲"),turn(2),turn(3,"乙", removed="1", retire=True)]
    view = policy(rows, allowed=rows[:2])
    assert [t.run_id for t in view.select(False)] == ["2"]
    assert view.lookup("查询") == ["2"]


def test_edit_is_applied_only_to_new_turn_and_survives_reload():
    a = turn(1, "原约定")
    view = policy([a], "改为乙")
    edit = view.tools(True, 1)[-1]
    edit.invoke(dict(action="replace", old_turn=1, quote=""))
    assert view.pending is None
    edit.invoke(dict(action="replace", old_turn=1, quote="改为乙"))
    assert policy([a]).core == {1:"1"}
    b = view.attach(turn(2).model_copy(update={"question":"改为乙"}), None, SimpleNamespace(reports=[]))
    assert policy([a,b]).core == {2:"2"}
    assert "1" not in policy([a,b]).available


def test_core_is_protected_under_pressure():
    counter = SimpleNamespace(is_estimated=True, count_request=lambda messages, tools: sum(len(m.content) for m in messages))
    history = [(HumanMessage(content="甲", name="core_memory"), AIMessage(content="好")),
               (HumanMessage(content="旧"*100), AIMessage(content="好"))]
    result = build_context([HumanMessage(content="查")], history=history, tools=[], counter=counter,
                           budget=ContextBudget(context_window=40, reserved_output=1, safety_margin=0))
    assert [m.content for m in result.messages] == ["甲","好","查"]


def test_cosine_fallback():
    vectors = SessionVectors(lambda _: [1,0])
    rows = {str(i):turn(i).model_copy(update={"memory_vector":v}) for i,v in enumerate(("[0,1]","[1,0]"),1)}
    assert vectors.rank(rows, vectors.encode("query")) == ["2","1"]


def test_rebuilding_cannot_delete_other_visible_pin():
    old = turn(1, "仍有效")
    view = policy([old], "请记住新约定")
    edit = view.tools(False)[-1]
    edit.invoke(dict(action="replace", old_turn=1, quote="新约定"))
    assert view.pending == ("pin", None, "新约定")
    fresh = view.attach(turn(2).model_copy(update={"question": view.question}), None, SimpleNamespace(reports=[]))
    assert policy([old, fresh]).core == {1:"1", 2:"2"}


def test_deletion_needs_same_source_and_no_model_paraphrase():
    old = [turn(1, "甲"), turn(2, "乙")]
    view = policy(old, "甲改为丙")
    edit = view.tools(True, 1)[-1]
    edit.invoke(dict(action="forget", old_turn=2))
    assert view.pending is None
    edit.invoke(dict(action="replace", old_turn=1, quote="错误复述"))
    assert view.pending == ("replace", "1", "甲改为丙")


def test_short_followup_also_reads_archive():
    view = policy([turn(1), turn(2)])
    assert [t.run_id for t in view.select(False)] == ["1","2"]
    assert view.tools(False)[0].name == "search_conversation_history"


def test_relative_year_inherits_last_delivered_dimension_after_metric_change():
    from reportweave.application.verification.requirements import extract_requirements
    rows = [turn(1), turn(2, single_fact=("600519", 2025, "销售费用", "母公司"))]
    task = extract_requirements("那上一年呢？", rows, extractor=make_extractor(
        lambda *_: '{"answer_mode":"structured","facts":[{"id":"f1","stock_code":"600519",'
                   '"year":2024,"metric":"营业收入","source":"那上一年呢？"}]}'))
    fact, = task.facts
    assert (fact.metric, fact.basis, fact.year) == ("销售费用", "母公司", 2024)


def test_normalize_only_known_basis_prefixed_metrics():
    from reportweave.application.verification.requirements import extract_requirements
    for label, expected in [("母公司销售费用","销售费用"), ("母公司自定义指标","母公司自定义指标")]:
        answer = {"answer_mode":"structured","facts":[dict(id="f1",stock_code="600519",
                  year=2024,metric=label,basis="母公司",source=label)]}
        task = extract_requirements(label, extractor=make_extractor(lambda *_: json.dumps(answer)))
        assert task.facts[0].metric == expected and task.facts[0].basis == "母公司"


def test_superseded_target_cannot_enable_edit_on_regular_query():
    view = policy([turn(1, "旧约定"), turn(2, "新约定", removed="1", retire=True)], "查询当年收入")
    assert not view.tools(True, 1)


def test_explicit_focus_ignores_reference_columns():
    def fact(label):
        return SimpleNamespace(metric=label, year=2025, basis="合并", citation=SimpleNamespace(document_version_id="d"))
    delivery = SimpleNamespace(facts=[fact("销售费用"), fact("管理费用")])
    scope = SimpleNamespace(reports=[SimpleNamespace(document_version_id="d", stock_code="600519")])
    for text, expected in [("切换到管理费用", "管理费用"), ("比较销售费用与管理费用", None)]:
        current = turn(1).model_copy(update={"question": text})
        meta = policy([],text).attach(current, delivery,scope).memory
        assert (meta.single_fact[2] if meta.single_fact else None) == expected


def test_analysis_as_a_noun_does_not_override_structured_query():
    from reportweave.application.verification.tasks import classify
    from reportweave.domain.requirements import TaskRequirements
    for q, expected in [("查询本次行业分析对象的净利润", False), ("查净利润并分析趋势", True)]:
        task = TaskRequirements(original_question=q, answer_mode="structured", operations={"numeric"},
                                facts=[dict(id="f1", stock_code="000651", year=2024, metric="净利润", source=q)])
        assert ("analyze" in classify(task).operations) == expected
