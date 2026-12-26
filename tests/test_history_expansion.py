"""回归历史金额选择与搜索权限，所有夹具只含本地虚构数据。"""
import json
from types import SimpleNamespace as NS

import pytest

from reportweave.agent.memory.basis import recent_basis
from reportweave.agent.memory.inputs import MemoryInputs
from reportweave.agent.memory.layers import HistoryView
from reportweave.agent.memory.lifecycle import Lifecycle
from reportweave.agent.memory.managed import ManagedHistory
from reportweave.agent.memory.session import InMemorySessionStore, SessionTurn, TurnMemory
from reportweave.application.verification.llm import make_extractor
from reportweave.application.verification.requirements import extract_requirements, standalone_query
from reportweave.domain.answers import Fact

Q = "上面两页金额较大那页的口径保留，按这个口径取000333的2025年营业收入。"
SCOPE = NS(index_version_id="v", reports=[NS(document_version_id=str(n), stock_code="000333", report_year=2024)
                                         for n in range(1, 7)])


def source(n, basis, value, unit="元"):
    rid = str(n)
    fact = Fact(id="f1", metric="营业收入", year=2024, basis=basis, value=value, unit=unit,
                citation=dict(document_version_id=rid, chunk_id="c", pdf_page=1, quote="核验原文"))
    turn = SessionTurn(run_id=rid, question="问题"+rid, answer="不要解析正文"+rid,
                       index_version_id="v", document_version_ids={rid},
                       evidence_refs=[dict(document_version_id=rid, chunk_id="c")],
                       memory=TurnMemory(number=n, single_fact=("000333",2024,fact.metric,basis)))
    return turn, fact


def owner_for(rows, q, denied=(), **kwargs):
    allowed = [t for t in rows if t.run_id not in denied]
    life = Lifecycle("agent", rows, allowed, "scoped")
    view = HistoryView("episodic", NS(count_request=lambda *_: 10), 32000)
    return ManagedHistory(rows, allowed, lambda _: "[1]", lambda *_: list(map(str,range(1,7))),
                          q, lifecycle=life, view=view, **kwargs)


@pytest.mark.parametrize("mode", ["current","catalog"])
@pytest.mark.parametrize("word,expected", [("较大","母公司"), ("较小","合并"), ("更高","母公司")])
def test_authorized_amounts_decide_before_agent_even_when_qu_omits_basis(mode, word, expected):
    q = Q.replace("较大", word)
    store = InMemorySessionStore()
    for row, f in (source(1,"合并","9999.99999999"),source(2,"母公司",1,"万元")):
        store.append_delivery("u","s",row,NS(facts=(f,)))
    owner = owner_for(store.load("u","s"),q)
    local = extract_requirements(q)
    assert len(local.facts)==1 and not standalone_query(q,local,None)
    if mode=="catalog":
        owner.inputs = MemoryInputs(owner,mode,local)
    owner.basis_choice = recent_basis(q,owner,SCOPE,lambda ids: store.comparison_facts("u","s",SCOPE,ids))
    history = owner.select(False)
    owner.lifecycle.bind(owner,history,False)
    owner.trace.bind(history)
    calls = []

    def extract(stage, prompt, payload):
        calls.append(stage)
        assert "9999.99999999元" in payload and "10000元" in payload and "不要解析正文" not in payload
        return json.dumps(dict(answer_mode="open",memory_delta=dict(use_state=True)))

    task = extract_requirements(q,history,extractor=make_extractor(extract).with_lifecycle(owner.lifecycle))
    chosen = owner.basis_choice.bind(task,local)
    assert calls==["extract"] and owner.trace.data["qu"]==[[1,2]]
    assert chosen.facts[0].basis == expected and chosen.facts[0].year == 2025
    assert owner.used == {"1","2"} and owner.allow_search
    assert not store.comparison_facts("other","s",SCOPE,["1"])
    assert not store.comparison_facts("u","s",NS(index_version_id="v", reports=[]),["1"])


@pytest.mark.parametrize("bad",["tie","denied","gap","unverified","different","unit","wrong_doc","empty"])
def test_no_fallback_after_pair_is_unavailable_or_incomparable(bad):
    rows, facts = zip(source(1,"合并",10),source(2,"合并",1),source(3,"母公司",1 if bad=="tie" else 2))
    owner = owner_for(rows[::2] if bad=="gap" else rows,Q,["2"] if bad=="denied" else [])
    saved = {r.run_id:[f] for r,f in zip(rows,facts)}
    if bad=="unverified":
        saved["2"] = []
    if bad=="wrong_doc":
        saved["2"] = [facts[0]]
    if bad in ("different","unit"):
        saved["2"] = [facts[1].model_copy(update={"year":2023} if bad=="different" else {"unit":"美元"})]
    loaded = []
    choice = recent_basis(Q,owner,SCOPE,None if bad=="empty" else lambda ids: loaded.extend(ids) or saved)
    assert "1" not in loaded and (bad!="denied" or not loaded)
    task = extract_requirements(Q)
    assert choice.bind(task,task).ambiguities and not choice.bind(task,task).facts
    assert bool(choice.rows) == (bad=="tie")


def test_history_dependency_gate_preserves_explicit_standalone_queries():
    for prefix in ("按上次的口径", "沿用前面那页", "照原口径", "参考第2轮", "按金额较小的口径"):
        q = prefix+"，取000333的2025年营业收入"
        assert not standalone_query(q,extract_requirements(q),None)
    q = "查000333的2025年母公司营业收入。"
    assert standalone_query(q,extract_requirements(q),None)
    assert extract_requirements(q).facts[0].basis == "母公司"
    assert recent_basis(q,None,None,None) is None


def test_progressive_search_is_bounded_and_charges_each_question_even_without_read():
    from langchain_core.messages import ToolMessage

    rows = [source(i,"合并",i)[0] for i in range(1,7)]
    owner = owner_for(rows,"找旧项目",denied=["2"],history_search="progressive")
    owner.allow_search = True
    owner.lifecycle.bind(owner,(),False)
    search, read = owner.tools(False)[:2]
    assert search.name=="search_conversation_history"
    first = json.loads(search.invoke(dict(query="项目")))
    assert first==[dict(turn=1, question="问题1", next=1, truncated=False)]
    assert owner.used=={"1"} and owner.lifecycle.visible=={1}
    page = search.invoke(dict(query="项目",offset=first[0]["next"]))
    assert json.loads(page)[0]["turn"]==3 and "解析正文" not in page
    assert owner.used=={"1","3"} and len(owner.trace.data["lookups"])==1
    owner.trace.agent([ToolMessage(name=search.name,content=page,tool_call_id="test")],())
    assert owner.trace.data["agent"]==[[3]]
    assert "不要解析正文3" in read.invoke(dict(turn=3))
    assert "未找到" in read.invoke(dict(turn=2))
    assert json.loads(search.invoke(dict(query="项目",offset=4)))[0]["next"] is None
    for invalid in (dict(query="项目",offset=-1),dict(query="项目",offset=5),dict(query=" ")):
        assert search.invoke(invalid)=="[]"
    assert owner.used=={"1","3","6"}
    assert all("问题" not in str(r) for r in owner.trace.data["receipts"])


def test_page_rechecks_exact_archive_even_when_ranking_is_cached():
    rows = [source(i,"合并",i)[0] for i in range(1,5)]
    owner = owner_for(rows,"找旧项目",history_search="progressive")
    owner.allow_search = True
    owner.lifecycle.bind(owner,(),False)
    search = owner.tools(False)[0]
    search.invoke(dict(query="项目"))
    owner.archive = lambda number: [rows[number-1]] if number!=2 else []
    owner.lifecycle.blocked.add("3")
    page = search.invoke(dict(query="项目",offset=1))
    assert json.loads(page)[0]["turn"]==4 and owner.used=={"1","4"}
    assert owner.trace.data["receipts"][-1]==dict(method="search",turns=[4])


def test_search_configuration_and_full_rollback(monkeypatch):
    from reportweave.agent.runtime.guards import GuardPolicy
    from reportweave.interfaces.runtime import build_chat

    assert GuardPolicy().history_search=="progressive"
    assert GuardPolicy(task_state="baseline").history_search=="full"
    assert GuardPolicy(memory_mode="classic").history_search=="full"
    with pytest.raises(ValueError):
        GuardPolicy(history_search="progressive",memory_mode="classic")
    monkeypatch.setenv("RW_HISTORY_SEARCH","progressive")
    chat = build_chat(None,None,None,NS(json_call=None),None,None,names={})
    assert chat.policy.history_search=="progressive"
    rows = [source(i,"合并",i)[0] for i in range(1,6)]
    owner = owner_for(rows,"查档",history_search="full")
    owner.allow_search = True
    owner.lifecycle.bind(owner,(),False)
    hits = json.loads(owner.tools(False)[0].invoke(dict(query="项目")))
    assert len(hits)==5 and all("preview" in row for row in hits)
    assert owner.used==set("12345")


def test_single_delivery_with_two_bases_and_incorrect_qu_guess():
    """同一轮的两行也必须有同一公司的核验出处，允许原问明确变更目标财年。"""
    row, first = source(1,"合并",20)
    second = first.model_copy(update=dict(basis="母公司", value=first.value+1, id="f2"))
    row = row.model_copy(update=dict(memory=TurnMemory(number=1, focus="两笔")))
    owner = owner_for([row],Q)
    choice = recent_basis(Q,owner,SCOPE,lambda ids: {"1":[first,second]})
    local = extract_requirements(Q)
    wrong = local.model_copy(update={"facts":(local.facts[0].model_copy(update={"basis":"合并"}),)})
    assert choice.bind(wrong,local).facts[0].basis=="母公司" and len(choice.rows)==1
    other = local.model_copy(update={"facts":(local.facts[0].model_copy(update={"year":2023}),)})
    assert choice.bind(other,local).ambiguities
    assert recent_basis("上面两笔金额较大的那家，按母公司口径取数。",owner,SCOPE,None) is None


def test_invalid_choice_cannot_be_bypassed_with_agent_text_or_new_facts():
    from reportweave.agent.memory.basis import BasisChoice, CLARIFY
    from reportweave.application.verification.verifier import DefaultAnswerVerifier, Review

    local = extract_requirements(Q)
    task = BasisChoice().bind(local,local)
    for guess in ("按合并口径计算。", '{"additions":[{"id":"f1"}],"analysis":"猜母公司"}'):
        review = Review(task,SCOPE,DefaultAnswerVerifier())
        review.required_clarification = task.ambiguities[0]
        run = NS(answer=guess,tool_exchanges=lambda: ())
        assert review(run).status=="pass"
        assert review.delivery.text==CLARIFY and not review.delivery.facts
