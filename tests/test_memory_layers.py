import json
from types import SimpleNamespace

import pytest

from reportweave.agent.memory.layers import HistoryView, digest, excerpts
from reportweave.agent.memory.managed import ManagedHistory
from reportweave.agent.memory.session import SessionTurn, TurnMemory
from reportweave.agent.runtime.guards import RunStopped


class Counter:
    def count_request(self, messages, tools):
        return sum(len(m.content) for m in messages)


def item(n, text="可选方案", **attrs):
    return SessionTurn(run_id=str(n), question="指定保留约定", answer=text,
                       index_version_id="idx", document_version_ids={"d"},
                       memory=TurnMemory(number=n, **attrs))


def make(rows, mode="episodic", question="接着说", **kwargs):
    return ManagedHistory(rows, rows, lambda q: "[1,0]", lambda rows,v: list(rows), question,
                          view=HistoryView(mode, Counter(), 6000), **kwargs)


def test_layers_do_not_truncate_or_drop_pins():
    old = item(1, quote="保留约定")
    long = item(2,"前提。" + "背景。" * 900 + "结论。")
    assert [x.run_id for x in make([old,long]).select(True)] == ["1"]
    assert [x.run_id for x in make([old,long],"layered").select(False)] == ["1"]
    selected = make([old,long]).select(False)
    assert len(selected) == 2 and "保留约定" in selected[0].question
    assert "前提。 […] 结论。" in selected[1].answer
    assert "回读" in excerpts("单句"*400)


def test_archive_read_pages_and_inheritance():
    old = item(2,"正文"*2000)
    def archive(**kw):
        return [old] if kw.get("number") == 2 or kw.get("vector") else []
    history = make([item(151)],question="第2轮说了什么", archive=archive)
    assert history.select(False)[0].run_id == "2"
    search, read = history.tools(False)
    assert json.loads(search.invoke(dict(query="查询")))[0]["turn"] == 2
    assert "未找到" in read.invoke(dict(turn=1))
    offset, result = 0, ""
    while offset is not None:
        page = json.loads(read.invoke(dict(turn=2, offset=offset)))
        result += page["original"]
        offset = page["next"]
    assert result == "用户：" + old.question + "\n历史回答：" + old.answer
    assert history.used == {"2"} and history.number == 152


def test_retired_turn_cannot_be_read():
    history = make([item(1,quote="指定"),item(2,removed="1",retire=True)])
    history.select(False)
    _, read = history.tools(False)
    assert "未找到" in read.invoke(dict(turn=1))
    assert not history.used


@pytest.mark.parametrize("mode", ["layered","episodic","semantic"])
def test_summary_only_on_eligible_write_then_reuse(mode):
    calls = []
    def model(stage,system,payload):
        calls.append(stage)
        return json.dumps(dict(summary="摘要内容",anchor="结论。"))
    scope = SimpleNamespace(reports=[])
    h = make([], mode, summarize=model)
    long = item(1,"背景。"*500 + "结论。")
    assert not h.attach(item(1),None,scope).memory.summary
    assert not h.attach(long,SimpleNamespace(pending_review=["x"]),scope).memory.summary
    saved = h.attach(long,None,scope)
    assert saved.answer == long.answer
    other = make([saved,item(2)],mode,summarize=model)
    for _ in range(2):
        view = other.select(False)
        if mode == "semantic":
            assert "摘要内容" in view[0].answer
    assert calls == (["memory_summary"] if mode == "semantic" else [])


def test_failure_does_not_invent_a_summary():
    turn = item(1,"完整句。" * 200)
    assert not digest(turn,lambda *_:'{"summary":"改写","anchor":"不存在"}')
    assert not digest(turn,lambda *_:"invalid")
    def stop(*_):
        raise RunStopped("budget_exhausted", "无剩余预算")
    assert not digest(turn,stop)
    def cancel(*_):
        raise RunStopped("cancelled","停止")
    with pytest.raises(RunStopped):
        digest(turn,cancel)


@pytest.mark.parametrize("override, expected", [
    (None, "episodic"), ("semantic", "semantic"), ("classic", "classic"),
])
@pytest.mark.parametrize("session_override, policy", [(None, "agent"), ("events", "events")])
def test_chat_memory_default_and_explicit_overrides(monkeypatch, override, expected, session_override, policy):
    from reportweave.interfaces.runtime import build_chat

    monkeypatch.delenv("RW_SESSION_POLICY", raising=False)
    if session_override:
        monkeypatch.setenv("RW_SESSION_POLICY", session_override)
    monkeypatch.delenv("RW_MEMORY_MODE", raising=False)
    if override:
        monkeypatch.setenv("RW_MEMORY_MODE", override)
    chat = build_chat(None, None, None, SimpleNamespace(json_call=None), None, None,
                      names={}, memory_encode=lambda _: [1.0])
    assert chat.memory_vectors is not None
    assert chat.policy.memory_mode == expected
    assert chat.policy.session_policy == policy
