"""授权可用性与语义指代分开断言。两个策略使用同一原始顺序，不启动外部模型。"""
import json
from types import SimpleNamespace as NS

import pytest

from reportweave.agent.memory.inputs import MemoryInputs
from reportweave.agent.memory.layers import HistoryView
from reportweave.agent.memory.lifecycle import Change, Lifecycle, SessionState
from reportweave.agent.memory.managed import ManagedHistory
from reportweave.agent.memory.session import SessionTurn, TurnMemory
from reportweave.application.verification.llm import make_extractor
from reportweave.application.verification.requirements import extract_requirements, standalone_query


def row(n, code=None, **kw):
    """首轮是主线。后续插问和闲聊仅保留主线引用。"""
    state = SessionState(sources={"entities":"1"}, fields={"entities":(code,)} if n==1 else {})
    fact = (code, 2025, "营业收入", "合并") if code else None
    return SessionTurn(run_id=str(n), question=code or "谢谢", answer=f"内容{n}",
                       document_version_ids={str(n)}, index_version_id="idx",
                       memory=TurnMemory(number=n, single_fact=fact, state=state, **kw))


MAIN, SIDE = row(1,"000001"), row(2,"000002")


def prepare(mode, question, rows=(MAIN, SIDE), deny=()):
    allowed = [r for r in rows if r.memory.number not in deny]
    life = Lifecycle("agent", rows, allowed, "scoped")
    view = HistoryView("episodic", NS(count_request=lambda *_:5), 32000)
    owner = ManagedHistory(rows, allowed, None, None, question, view=view, lifecycle=life)
    local = extract_requirements(question)
    if mode != "current":
        owner.inputs = MemoryInputs(owner, mode, local)
    independent = standalone_query(question, local, {})
    history = owner.select(independent)
    life.bind(owner, history, independent)
    owner.trace.bind(history)
    return owner, history


@pytest.mark.parametrize("mode", ["current","catalog","direct","adaptive"])
@pytest.mark.parametrize("question", ["上一年呢？", "刚才那家呢", "它呢", "2024年的呢"])
def test_missing_recent_never_rewinds_to_authorized_main(mode, question):
    owner, history = prepare(mode, question, deny=[2])
    assert not history and not owner.lifecycle.origins and not owner.trace.data["lookups"]
    assert set(owner.lifecycle.context) == {"指代提示"}
    assert not owner.locate(2)
    if owner.inputs:
        for role in ("main", "recent"):
            with pytest.raises(ValueError):
                owner.inputs.resolve({"memory_read":[{"role":role}]})
    assert owner.locate(1) == ["1"]  # 没有全局禁用授权回读


@pytest.mark.parametrize("mode", ["current","catalog"])
def test_pinned_fact_and_qu_guess_cannot_restore_missing_year(mode):
    pin = row(1, "000001", quote="000001")
    owner, history = prepare(mode, "那上一年呢？", (pin,SIDE), [2])
    assert history[0].run_id == "1"
    prompts = []

    def guess(stage, prompt, payload):
        prompts.append(payload)
        return json.dumps(dict(answer_mode="structured", facts=[dict(
            id="f1",stock_code="000001",year=2024,metric="营业收入",source=owner.question)]))

    task = extract_requirements(owner.question, history, extractor=make_extractor(guess).with_lifecycle(owner.lifecycle))
    assert task.ambiguities and not task.facts
    assert len(prompts) == 1 and "000002" not in prompts[0] and "内容2" not in prompts[0]


@pytest.mark.parametrize("mode", ["current","catalog"])
def test_lost_main_does_not_select_recent_and_the_reverse_is_independent(mode):
    owner, history = prepare(mode, "回到主线", deny=[1])
    assert not history and not owner.lifecycle.origins and owner.focus.unresolved
    for question, hidden, wanted in [("继续主线",2,1), ("刚查那家",1,2), ("第1轮那家",2,1)]:
        owner, history = prepare(mode, question, deny=[hidden])
        assert not owner.focus.unresolved
        selected = {t.memory.number for t in (*history, *owner.lifecycle.origins)}
        assert selected.union(owner.trace.data.get("catalog", [])) == {wanted}
        assert not owner.trace.data["lookups"]


@pytest.mark.parametrize("mode", ["current","catalog"])
def test_temporary_is_not_recent_and_authority_still_takes_precedence(mode):
    temp = row(2,"000002",event=Change(transition="temporary",expired=("2",)))
    owner, history = prepare(mode, "刚才那家呢", (MAIN,temp))
    assert owner.focus.unresolved and not history
    owner, _ = prepare(mode, "那份底稿里的那家公司呢", (MAIN,temp))
    assert owner.focus.confirm_main and set(owner.focus.roles)=={"main"}
    assert "指代提示" in owner.lifecycle.context
    owner, _ = prepare(mode, "刚才那笔营业收入呢", (MAIN,temp))
    assert owner.focus.confirm_main and "recent" not in owner.focus.roles
    owner, _ = prepare(mode, "上一年呢", (MAIN,temp))
    assert owner.focus.unresolved and not owner.focus.confirm_main
    owner, history = prepare(mode, "那份底稿里的那家公司呢", (MAIN,temp), [2])
    assert owner.focus.unresolved and not owner.focus.confirm_main and not history


def test_skip_chat_but_stop_at_incomplete_focus_retirement_or_window_gap():
    owner, _ = prepare("catalog", "上一年呢", (MAIN,SIDE,row(3)))
    assert owner.inputs.roles["recent"] == SIDE
    for rows in ((MAIN,SIDE,row(3,removed="2",retire=True)), (MAIN,row(104)),
                 (MAIN,row(2,focus="多项待核验"))):
        owner, _ = prepare("catalog", "上一年呢", rows)
        assert not owner.inputs.roles


def test_weak_pronoun_with_two_active_roles_and_explicit_ordinal():
    owner, _ = prepare("catalog","前面那家公司呢")
    assert set(owner.inputs.roles)=={"main","recent"}
    owner, hist = prepare("current","前面那家公司呢")
    assert set(t.run_id for t in hist)=={"1","2"}
    for mode in ("current","catalog"):
        owner, hist = prepare(mode,"给我第2轮的公司",deny=[2])
        assert not hist and not owner.lifecycle.origins and not owner.trace.data.get("catalog")


@pytest.mark.parametrize("text,expected", [
    ("新表看甲公司，给2025年合并营业成本。",True),
    ("新表看000001，给2025年母公司营业收入。",True),
    ("甲公司2025年合并管理费用和乙公司2024年合并销售费用。",True),
    ("甲公司上次那项，2025年合并营业成本。",False),
    ("甲公司和乙公司，上一年呢？",False),
    ("甲公司，2025年合并营业成本或销售费用。",False),
    ("甲公司，2024年和2025年营业收入。",False),
])
def test_preload_gate_is_not_a_financial_contract(text, expected):
    companies = {"000001":"甲公司","000002":"乙公司"}
    local = extract_requirements(text,companies=companies)
    assert standalone_query(text,local,companies) is expected
    if text.startswith("新表"):
        assert not local.facts
