"""Check memory transitions using arbitrary non-financial labels and isolated histories."""
import json
from types import SimpleNamespace

import pytest

from reportweave.agent.memory.lifecycle import Change, Lifecycle, SessionState
from reportweave.agent.memory.managed import ManagedHistory
from reportweave.agent.memory.session import SessionTurn, TurnMemory
from reportweave.application.verification.llm import make_extractor


def turn(n, question, **fields):
    return SessionTurn(run_id=f"r{n}", index_version_id="index", question=question,
                       document_version_ids={"doc"}, answer="收到",
                       memory=TurnMemory(number=n, **fields))


def start(rows, q, *, target=0, edit=True, mode="agent", visible=None):
    allowed = rows if visible is None else visible
    life = Lifecycle(mode, rows, allowed)
    owner = ManagedHistory(rows, allowed, lambda _: "[1]", lambda rows,v: list(rows), q, lifecycle=life)
    selected = owner.select(False)
    life.bind(owner, selected, False)
    tools = {t.name:t for t in owner.tools(edit,target)}
    return owner, life, tools


def finish(owner):
    return owner.attach(turn(owner.number,owner.question),None,SimpleNamespace(reports=[]))


def test_edit_non_resident_and_invalidate_related_only():
    rows = [turn(i,name,quote=name) for i,name in enumerate(("甲蓝","乙绿","丙黄"),1)]
    rows.append(turn(4,"继续甲",event=Change(depends=("r1",))))
    owner, life, tools = start(rows,"甲改紫",target=1)
    assert 1 not in owner.core and 1 in life.active
    tools["edit_core_memory"].invoke(dict(action="replace",old_turn=1,quote="甲改紫"))
    assert 1 in start(rows,"取消未提交编辑")[1].active
    rows.append(finish(owner))
    next_owner, journal,_ = start(rows,"继续")
    assert set(journal.active)=={2,3,5}
    assert "r1" not in next_owner.available and "r4" not in next_owner.available
    assert not start(rows,"看旧记录",visible=rows[:-1])[1].active.get(1)


def test_unpin_keeps_validity_and_cannot_resurrect_retired():
    first = turn(1,"约定",quote="约定")
    owner, _, tools = start([first],"移出",target=1)
    tools["edit_core_memory"].invoke(dict(action="unpin",old_turn=1))
    rows=[first,finish(owner)]
    owner, life, tools = start(rows,"撤销",target=1)
    assert not owner.core and set(life.active)=={1}
    tools["edit_core_memory"].invoke(dict(action="forget",old_turn=1))
    rows.append(finish(owner))
    owner, life, tools = start(rows,"查",visible=rows[:2])
    assert not life.active and not owner.locate(1)


def test_temporary_and_switch_are_different():
    state = SessionState(fields={"topic":("早班",)}, sources={"topic":"r1"})
    first = turn(1,"早班",quote="早班",event=Change(scope="topic"),state=state)
    owner, life, tools = start([first],"临时")
    assert life.propose(dict(transition="temporary"))
    tools["edit_core_memory"].invoke(dict(action="pin",quote="临时"))
    temp = finish(owner)
    assert temp.memory.state == state and not temp.memory.quote
    owner, life, _ = start([first,temp],"夜班")
    assert set(life.active)=={1} and life.state == state
    assert life.propose(dict(transition="switch",topic="夜班"))
    last = finish(owner)
    assert last.memory.state.fields=={"topic":("夜班",)}
    assert last.memory.event.expired==("r1",)
    assert not start([first,temp,last],"继续")[1].active


def test_agent_can_repair_only_with_visible_unique_source():
    rows = [turn(1,"东线走左",quote="东线走左"),turn(2,"西线走右",quote="西线走右")]
    owner, life, tools = start(rows,"东线走中",target=2)
    patch = tools["reconcile_memory"]
    for anchor in ("走","西线",""):
        patch.invoke(dict(source_turn=1,anchor=anchor))
        assert life.target==2
    patch.invoke(dict(source_turn=1,anchor="东线"))
    assert life.target==1 and "待核对编辑轮号" in life.message()
    tools["edit_core_memory"].invoke(dict(action="replace",quote="东线走中",old_turn=1))
    saved=finish(owner)
    assert saved.memory.removed=="r1" and saved.memory.event.corrected


def test_no_merging_different_scopes_or_guessed_content():
    rows=[turn(1,"读原文",quote="读原文"),turn(2,"读原文",quote="读原文",event=Change(scope="topic"))]
    _, life, tools = start(rows,"整合重复项")
    tools["reconcile_memory"].invoke(dict(source_turn=1,duplicate_turn=2))
    assert not life.pending
    assert not life.propose(dict(objective="猜测"))
    assert not life.propose(dict(uses=[10]))
    rows[1]=turn(2,"读原文",quote="读原文")
    owner, life, tools=start(rows,"整合重复项")
    tools["reconcile_memory"].invoke(dict(source_turn=1,duplicate_turn=2))
    saved=finish(owner)
    assert saved.memory.removed=="r2" and saved.memory.event.action=="merge"


@pytest.mark.parametrize("mode",["events","state","agent"])
def test_same_qu_request_and_no_generated_facts(mode):
    owner, life, tools=start([],"切到路线规划",mode=mode)
    calls=[]
    def call(stage, prompt, data):
        calls.append((stage,json.loads(data)))
        return json.dumps({"answer_mode":"open","memory_delta":{"transition":"switch","topic":"路线规划"}})
    extract=make_extractor(call).with_lifecycle(life)
    extract(owner.question,[])
    saved=finish(owner)
    assert len(calls)==1 and calls[0][0]=="extract"
    assert ("reconcile_memory" in tools)==(mode=="agent")
    if mode=="events":
        assert saved.memory.state is None
    else:
        assert saved.memory.state.fields=={"topic":("路线规划",)}
        assert saved.memory.state.sources=={"topic":"r1"}


def test_revoked_origin_and_malformed_delta_do_not_leak():
    state=SessionState(fields={"preference":("保密",)},sources={"preference":"r1"})
    row=turn(1,"保密",state=state,quote="保密")
    owner,life,tools=start([row],"继续",visible=[])
    assert not life.propose(dict(transition="bad"))
    assert not life.context and not owner.available
    assert "保密" not in life.message()
