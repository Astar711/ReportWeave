"""Exercise topic scope and authorization without relying on report-specific wording."""
from types import SimpleNamespace

import pytest

from reportweave.agent.memory.lifecycle import Lifecycle, SessionState
from reportweave.agent.memory.managed import ManagedHistory
from reportweave.agent.memory.session import SessionTurn, TurnMemory


def row(n, state=None):
    return SessionTurn(run_id=str(n), question="甲乙", answer="答", index_version_id="idx",
                       document_version_ids={str(n)}, memory=TurnMemory(number=n, state=state))


def primary(n=1):
    return row(n, SessionState(fields={"topic": ("甲",), "preference": ("乙",)},
                               sources={"topic": str(n), "preference": str(n)}))


def start(rows, strategy="scoped", independent=True, allowed=None):
    visible = rows if allowed is None else allowed
    life = Lifecycle("agent", rows, visible, strategy)
    owner = ManagedHistory(rows, visible, lambda _: "[1]", lambda rows, _: list(rows),
                           "乙", lifecycle=life)
    selected = owner.select(independent)
    life.bind(owner, selected, independent)
    owner.trace.bind(selected)
    return life


def commit(life):
    return life.owner.attach(row(life.owner.number), None, SimpleNamespace(reports=[]))


@pytest.mark.parametrize("strategy", ["fields","scoped","recover"])
def test_detached_side_turn_does_not_copy_hidden_fields(strategy):
    main = primary()
    life = start([main], strategy)
    assert not life.origins and not life.context
    assert life.propose(dict(transition="temporary"))
    side = commit(life)
    assert side.memory.state.fields == {}
    assert side.memory.state.sources == main.memory.state.sources
    assert not start([main, side], strategy, allowed=[side]).state.fields
    restored = start([main, side], strategy, False, [main])
    assert restored.state == main.memory.state
    assert restored.origins == [main]


def test_switch_keeps_session_preference_with_its_own_permission():
    main = primary()
    life = start([main])
    assert life.propose(dict(transition="switch", topic="乙", use_state=False))
    new = commit(life)
    assert new.memory.state.fields == {"topic": ("乙",)}
    assert start([main,new],allowed=[new]).state.fields == {"topic": ("乙",)}
    assert start([main,new]).state.fields == {"topic": ("乙",), "preference": ("乙",)}


def test_qu_exposure_cannot_be_erased_by_agent_view():
    main = primary()
    life = start([main], independent=False)
    life.owner.trace.qu([])
    assert life.propose(dict(use_state=False))
    assert "上次任务" not in life.message() and life.decision()["hold"]
    life.owner.trace.agent([], ())
    assert life.owner.trace.data["agent"] == [[]]
    assert life.owner.trace.seen == {"1"} and life.origins == [main]
    assert life.propose(dict(transition="switch", use_state=True))
    assert not life.decision()["hold"] and "上次任务" in life.message()


def test_recovery_is_explicit_bounded_and_authorized():
    first, second = primary(), primary(2)
    life = start([first,second], "recover", False)
    tools = {t.name:t for t in life.tools(False,0)}
    tool = tools["restore_task"]
    tool.invoke({"turn":3})
    assert not life.restored
    tool.invoke({"turn":1})
    assert life.restored == 1 and life.state.sources == {"topic":"1", "preference":"2"}
    tool.invoke({"turn":2})
    assert life.restored == 1
    denied = start([first,second],"recover",False,[second])
    denied.tools(False,0)[-1].invoke({"turn":1})
    assert not denied.restored
    assert "restore_task" not in {t.name for t in start([first]).tools(False,0)}


def test_missing_source_fails_closed():
    orphan = row(3,SessionState(fields={"topic":("隐藏值",)}, sources={"topic":"0"}))
    assert not start([orphan],independent=False).state.fields


@pytest.mark.parametrize("override, expected", [(None, "scoped"), ("recover", "recover"),
                                                ("baseline", "baseline")])
def test_shared_chat_task_state_configuration(monkeypatch, override, expected):
    from reportweave.interfaces.runtime import build_chat

    for name in ("RW_TASK_STATE", "RW_SESSION_POLICY", "RW_MEMORY_MODE", "RW_MEMORY_RETRIEVAL"):
        monkeypatch.delenv(name, raising=False)
    if override:
        monkeypatch.setenv("RW_TASK_STATE", override)
    chat = build_chat(None, None, None, SimpleNamespace(json_call=None), None, None,
                      names={}, memory_encode=lambda _: [1.0])
    policy = chat.policy
    assert policy.task_state == expected
    assert (policy.session_policy, policy.memory_mode, policy.memory_retrieval) == (
        "agent", "episodic", "diverse")
    tools = start([primary()], strategy=policy.task_state, independent=False).tools(False, 0)
    assert ("restore_task" in {t.name for t in tools}) == (expected == "recover")
