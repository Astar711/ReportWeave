"""真实 QU 契约、角色来源、降级与授权。只替换模型和外部服务。"""
import json
from types import SimpleNamespace as NS

import pytest

from reportweave.agent.memory.inputs import MemoryInputs, dimensions
from reportweave.agent.memory.layers import HistoryView
from reportweave.agent.memory.lifecycle import Lifecycle, SessionState
from reportweave.agent.memory.managed import ManagedHistory
from reportweave.agent.memory.session import FocusItem, SessionTurn, TurnMemory
from reportweave.agent.runtime.guards import GuardPolicy
from reportweave.application.conversation.turn_execution import TurnExecutor, _build_turn
from reportweave.application.verification.llm import make_extractor
from reportweave.application.verification.requirements import extract_requirements


MAIN = FocusItem(code="000001", metric="净利润", year=2023, basis="母公司", report_year=2024)
SIDE = FocusItem(code="000002", metric="营业收入", year=2025, basis="合并", report_year=2025)


def row(n, *items, pin=False):
    state = SessionState(fields={"entities": (MAIN.code,)} if n == 1 else {}, sources={"entities":"1"})
    memory = TurnMemory(number=n, state=state, targets=items, quote="约定" if pin else "")
    return SessionTurn(run_id=str(n), question="约定", answer="旧回答", index_version_id="v",
                       document_version_ids={str(n)}, memory=memory)


def prepare(mode, question="前一年呢", rows=None, visible=None, independent=False):
    rows = [row(1, MAIN),row(2, SIDE)] if rows is None else rows
    visible = rows if visible is None else visible
    life = Lifecycle("agent", rows, visible, "scoped")
    counter = NS(count_request=lambda *_: 5)
    owner = ManagedHistory(rows, visible, lambda _: "[1]", None, question, lifecycle=life,
                           view=HistoryView("episodic", counter, 32000))
    local = NS(facts=[1] if independent else [], ambiguities=[])
    owner.inputs = MemoryInputs(owner, mode, local)
    history = owner.select(independent)
    life.bind(owner, history, independent)
    owner.trace.bind(history)
    return owner, history


def extract(owner, history, *outputs):
    calls = []

    def call(stage, prompt, payload):
        assert stage == "extract" and '"memory_read":' in prompt
        calls.append(json.loads(payload))
        return json.dumps(dict(answer_mode="structured", **outputs[len(calls)-1]))

    extractor = make_extractor(call).with_lifecycle(owner.lifecycle)
    task = extract_requirements(owner.question, history, extractor=extractor)
    assert len(calls) == len(outputs)
    return task, calls


@pytest.mark.parametrize("mode,question,expected", [
    ("catalog","刚查那家",set()), ("direct","独立问题",{"main","recent"}),
    ("adaptive","独立问题",set()), ("adaptive","继续主线",{"main"}),
    ("adaptive","刚才那笔",{"recent"}), ("adaptive","两边分别列出",{"main","recent"}),
    ("adaptive","第1轮查的公司",set()),
])
def test_preload_uses_only_selected_roles(mode, question, expected):
    owner, history = prepare(mode, question, independent=True)
    context = owner.lifecycle.context
    assert {k for k,v in context.items() if "targets" in v} == expected
    assert {k for k,v in context.items() if "fields" in v} == {"main","recent"} - expected
    assert {r.run_id for r in owner.lifecycle.origins} == {
        str(context[role]["turn"]) for role in expected}
    assert [t.memory.number for t in history] == ([1] if question.startswith("第") else [])
    assert {"search_conversation_history","read_conversation_turn"} <= {t.name for t in owner.tools(False)}


def test_catalog_one_call_and_no_hidden_values():
    owner, history = prepare("catalog")
    task, calls = extract(owner, history, dict(memory_read=[dict(role="recent", shift=-1)]))
    assert "净利润" not in str(calls) and "营业收入" not in str(calls)
    fact, = task.facts
    assert (fact.stock_code, fact.year, fact.report_year, fact.source) == ("000002",2024,None,owner.question)
    owner.trace.agent([], ())
    assert owner.trace.data["qu"] == [[]] and owner.trace.data["agent"] == [[2]]
    assert owner.trace.data["bound"] == [2] and owner.lifecycle.origins == [owner.available["2"]]


def test_multiple_targets_keep_order_and_report_year_separate():
    owner, history = prepare("catalog", "后项改年份，前项看比较列", rows=[row(1, MAIN, SIDE)])
    task, _ = extract(owner, history, dict(memory_read=[
        dict(role="main", item=2, year=2024), dict(role="main", item=1, report_year=2024)]))
    assert [(f.stock_code, f.year, f.metric, f.basis, f.report_year) for f in task.facts] == [
        ("000002", 2024, "营业收入", "合并", None), ("000001", 2023, "净利润", "母公司", 2024)]
    assert owner.trace.data["bound"] == [1]


@pytest.mark.parametrize("bad", [dict(role="main"), dict(role="recent",item=3),
                                 dict(role="recent",item=True), dict(role="main",item=2,year=2022,shift=-1),
                                 dict(role="main",item=1,amount=123), dict(role="secret")])
def test_rejected_read_has_no_side_effects(bad):
    owner, history = prepare("catalog", rows=[row(1, MAIN, SIDE)])
    task, _ = extract(owner, history, dict(memory_read=[dict(role="main", item=1), bad]),
                      dict(ambiguities=["请选择公司"]))
    assert not task.facts and task.ambiguities
    assert owner.trace.data["bound"] == [] and not owner.lifecycle.origins


def test_revoked_primary_cannot_be_substituted_or_reread():
    main, side = row(1,MAIN), row(2,SIDE)
    owner, history = prepare("direct", rows=[main,side], visible=[side])
    assert "main" not in owner.lifecycle.context and not owner.locate(1)
    with pytest.raises(ValueError):
        extract(owner,history,*[dict(memory_read=[dict(role="main")])]*2)
    assert not owner.inputs.bound and owner.lifecycle.origins == [side]


def test_pin_does_not_override_relative_role_read():
    pin = row(1, MAIN, pin=True)
    pin = pin.model_copy(update=dict(memory=pin.memory.model_copy(update=dict(
        single_fact=(MAIN.code,MAIN.year,MAIN.metric,MAIN.basis)))))
    owner, history = prepare("catalog", rows=[pin, row(2, SIDE)])
    task, _ = extract(owner,history,dict(memory_read=[dict(role="recent",shift=-1)]))
    assert history and task.facts[0].stock_code == SIDE.code and task.facts[0].year == 2024


@pytest.mark.parametrize("mode,remains", [("catalog", True), ("direct", False)])
def test_independent_switch_and_transitive_revocation(mode, remains):
    owner, history = prepare(mode, independent=True)
    extract(owner, history, dict(memory_delta=dict(transition="switch",use_state=False)))
    scope = NS(index_version_id="v", reports=[NS(document_version_id="1")])

    def derive(n, prior):
        result = NS(answer="换算值", state=NS(run_id=str(n)), tool_exchanges=lambda: ())
        return _build_turn("换算",result,prior,scope)

    # 仅依赖实际展示的历史。即使 QU 自报未使用，已经展示的来源也不能移除。
    first = derive(3, tuple(owner.lifecycle.origins))
    second = derive(4, (first,))
    third = derive(5, (second,))
    assert first.document_version_ids == third.document_version_ids
    visible = TurnExecutor._load_history(None, "u", "s", scope, snapshot=[first,second,third])
    assert len(visible) == (3 if remains else 0)


def test_legacy_row_and_pending_review_are_not_mixed():
    old = row(1).memory.model_copy(update=dict(single_fact=("000001",2024,"净利润","合并")))
    assert dimensions(NS(memory=old))[0].report_year is None
    owner, _ = prepare("catalog")
    fact = NS(citation=NS(document_version_id="d"),year=2024,metric="净利润",basis="合并",unit="元")
    scope = NS(reports=[NS(document_version_id="d",report_year=2025,stock_code="000001")])
    for facts, pending, size in [([fact], [], 1), ([fact], [1], 0), ([fact]*9, [], 0)]:
        turn = owner.attach(row(3), NS(facts=facts,pending_review=pending), scope)
        assert len(dimensions(turn)) == size
        if size:
            assert dimensions(turn)[0].report_year == 2025


def test_runtime_feature_flag_and_incompatible_combinations(monkeypatch):
    from reportweave.interfaces.runtime import build_chat
    assert GuardPolicy().memory_input == "current"
    for other in [dict(session_policy="events"),dict(task_state="recover"),dict(memory_mode="classic")]:
        with pytest.raises(ValueError):
            GuardPolicy(memory_input="catalog", **other)
    monkeypatch.setenv("RW_MEMORY_INPUT","adaptive")
    chat = build_chat(None,None,None,NS(json_call=None),None,None,names={},memory_encode=lambda _:[1.0])
    assert chat.policy.memory_input == "adaptive"
