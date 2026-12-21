from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from pydantic import ValidationError

from reportweave.agent.memory.session import EvidenceRef, InMemorySessionStore, SessionTurn


def turn(key="r", **changes):
    data = dict(run_id=key, question="营收？", answer="见年报", index_version_id="idx",
                document_version_ids={"doc"}, evidence_refs=[EvidenceRef(document_version_id="doc", chunk_id="c")])
    return SessionTurn(**(data | changes))


def test_isolation_and_clear():
    store = InMemorySessionStore()
    for user, session in [("a", "1"), ("b", "1"), ("a", "2")]:
        store.append(user, session, turn(answer=user + session))
    assert store.load("a", "1")[0].answer == "a1"
    store.clear("a", "1")
    store.clear("a", "1")
    assert store.load("a", "1") == ()
    assert store.load("b", "1")[0].answer == "b1"
    assert store.load("a", "2")[0].answer == "a2"


def test_capacity_and_snapshot():
    store = InMemorySessionStore(max_sessions=2, max_turns=2)
    store.append("u", "a", turn("1"))
    snapshot = store.load("u", "a")
    store.append("u", "a", turn("2"))
    store.append("u", "a", turn("3"))
    store.append("u", "b", turn())
    assert [t.run_id for t in store.load("u", "a")] == ["2", "3"]
    assert store.load("u", "missing") == ()
    store.append("u", "c", turn())
    assert store.load("u", "b") == () and store.load("u", "a")
    assert len(snapshot) == 1 and snapshot[0].run_id == "1"
    with pytest.raises(ValidationError):
        snapshot[0].evidence_refs[0].chunk_id = "changed"


def test_duplicate_preserves_original_and_rejects_conflict():
    store = InMemorySessionStore()
    first = turn()
    store.append("u", "s", first)
    store.append("u", "s", turn(created_at=first.created_at + timedelta(seconds=1)))
    for changed in [turn(answer="改写"), turn(index_version_id="new")]:
        with pytest.raises(ValueError, match="冲突"):
            store.append("u", "s", changed)
    assert store.load("u", "s") == (first,)


def test_concurrent_commits():
    store = InMemorySessionStore(max_turns=50)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: store.append("u", "s", turn(str(i % 50))), range(200)))
    saved = store.load("u", "s")
    assert len(saved) == 50 and {t.run_id for t in saved} == set(map(str, range(50)))


def test_turn_contract():
    assert not turn(document_version_ids=set(), evidence_refs=()).document_version_ids
    for bad in [dict(document_version_ids=set()), dict(question=" "), dict(answer=""), dict(messages=[])]:
        with pytest.raises(ValidationError):
            turn(**bad)


@pytest.mark.parametrize("bad", [0, -1, True, 1.5])
def test_invalid_capacity(bad):
    with pytest.raises(ValueError):
        InMemorySessionStore(max_turns=bad)
    with pytest.raises(ValueError):
        InMemorySessionStore(max_sessions=bad)


@pytest.mark.parametrize("key", [("", "s"), ("u", " "), (" u", "s")])
def test_invalid_key(key):
    store = InMemorySessionStore()
    for op in (store.load, store.clear, lambda *args: store.append(*args, turn())):
        with pytest.raises(ValueError):
            op(*key)
