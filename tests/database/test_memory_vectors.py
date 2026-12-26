from uuid import UUID, uuid4

from reportweave.agent.memory.session import SessionTurn, TurnMemory
from reportweave.infrastructure.database.repositories.conversations import ConversationRepository
from reportweave.infrastructure.database.repositories.conversation_turns import TurnRepository
from reportweave.infrastructure.database.session_store import PostgresSessionStore


def test_vector_recall_and_scope_after_reopening(access_db, employee_factory):
    user, _ = employee_factory()
    other, _ = employee_factory()
    with access_db.sessions.begin() as s:
        s.connection().exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
        sid = ConversationRepository(s).create(user).id
        second = ConversationRepository(s).create(user).id

    def commit(owner, key, turn, delivery):
        with access_db.sessions.begin() as s:
            TurnRepository(s).append(UUID(owner), UUID(key), turn, {})

    store = PostgresSessionStore(access_db, commit)
    ids = []
    for i, (session, vector) in enumerate([(sid,"[1,0]"),(sid,"[0,1]"),(second,"[1,0]")], 1):
        rid = uuid4().hex
        ids.append(rid)
        store.append(str(user), str(session), SessionTurn(
            run_id=rid, index_version_id="idx", question="约定", answer="已确认",
            document_version_ids={"doc"}, memory=TurnMemory(number=i, quote="约定"), memory_vector=vector))
    reopened = PostgresSessionStore(access_db, commit)
    assert reopened.load(str(user), str(sid))[0].memory.quote == "约定"
    assert reopened.rank_memory(str(user), str(sid), ids, "[0,1]") == [ids[1], ids[0]]
    assert not reopened.rank_memory(str(other), str(sid), ids, "[0,1]")
    assert reopened.rank_memory(str(user), str(sid), ids[:1], "[0,1]") == ids[:1]
    narrow = PostgresSessionStore(access_db, commit, max_turns=1)
    assert len(narrow.load(str(user), str(sid))) == 2
    store.append(str(user), str(sid), SessionTurn(
        run_id=uuid4().hex, index_version_id="idx", question="撤销", answer="确认",
        document_version_ids={"doc"}, memory=TurnMemory(number=3, removed=ids[0], retire=True)))
    assert [r.run_id for r in narrow.load(str(user), str(sid))][:-1] == [ids[1]]
    from types import SimpleNamespace
    scope = SimpleNamespace(index_version_id="idx", reports=[SimpleNamespace(document_version_id="doc")])
    def recall(owner=user, session=sid, **kw):
        return [r.run_id for r in narrow.recall(str(owner), str(session), scope, **kw)]
    assert recall(number=1) == []  # retired even beyond the recent window
    assert recall(number=2) == [ids[1]]
    assert recall(vector="[1,0]") == [ids[1]]
    assert recall(other,number=2) == []
    assert recall(session=second,number=2) == []
    def hybrid(owner=user, **kw):
        dense, sparse, matches = narrow.recall(str(owner), str(sid), scope, hybrid_query="约定", **kw)
        return dense, sparse, [r.run_id for r in matches]
    assert hybrid(vector="[0,1]") == (ids[1:2], ids[1:2], ids[1:2])
    assert hybrid() == ([], ids[1:2], ids[1:2])
    assert hybrid(other) == ([], [], [])
    assert hybrid(blocked={ids[1]}, vector="[0,1]") == ([], [], [])
    scope.index_version_id = "changed"
    assert hybrid() == ([], [], [])
    assert recall(number=2) == []
    scope.index_version_id = "idx"
    scope.reports = []
    assert hybrid(vector="[0,1]") == ([], [], [])
    assert recall(vector="[1,0]") == []
    from reportweave.agent.memory.lifecycle import Lifecycle, Change
    store.append(str(user), str(sid), SessionTurn(
        run_id=uuid4().hex, index_version_id="idx", question="换题", answer="确认",
        document_version_ids={"doc"}, memory=TurnMemory(number=4, event=Change(expired=(ids[1],)))))
    store.append(str(user), str(sid), SessionTurn(
        run_id=uuid4().hex, index_version_id="idx", question="继续", answer="确认",
        document_version_ids={"doc"}, memory=TurnMemory(number=5)))
    window = narrow.load_lifecycle(str(user), str(sid))
    assert all(t.run_id != ids[2] for t in window)
    assert not Lifecycle("agent",window,window).active
    assert Lifecycle("agent",window,window).blocked == set(ids[:2])
    from reportweave.agent.memory.lifecycle import SessionState
    source = uuid4().hex
    for n, rid, fields in [(6,source,{"topic":("旧任务",)}), (7,uuid4().hex,{})]:
        state = SessionState(fields=fields, sources={"topic":source})
        store.append(str(user), str(sid), SessionTurn(
            run_id=rid, index_version_id="idx", question="问", answer="答",
            document_version_ids={str(n)}, memory=TurnMemory(number=n,state=state)))
    window = narrow.load_lifecycle(str(user), str(sid))
    assert Lifecycle("agent",window,window,"scoped").state.fields == {"topic":("旧任务",)}
    assert not Lifecycle("agent",window,[window[-1]],"scoped").state.fields
    store.clear(str(user), str(sid))
    assert not reopened.rank_memory(str(user), str(sid), ids, "[0,1]")
