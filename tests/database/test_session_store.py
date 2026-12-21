from uuid import uuid4

import pytest

from reportweave.agent.memory.session import SessionTurn
from reportweave.application.conversation.history import ConversationHistory
from reportweave.infrastructure.database.repositories.conversation_turns import TurnRepository
from reportweave.infrastructure.database.session_store import PostgresSessionStore


def test_read_window(access_db, enterprise, employee_factory):
    """模型窗口独立于历史分页，未知所有者无法读取或清空。"""
    e = enterprise
    other, _ = employee_factory()
    service = ConversationHistory(access_db, e.docs, lambda: e.manifest)
    key = service.create(e.token)["id"]

    def commit(caller, session, turn, delivery):
        """测试适配器按相同轮次保存证据与页面附件。"""
        from uuid import UUID
        with access_db.sessions.begin() as s:
            TurnRepository(s).append(UUID(caller), UUID(session), turn, delivery or {})

    store = PostgresSessionStore(access_db, commit, max_turns=1)
    ids = str(e.user), str(key)
    for i in range(2):
        turn = SessionTurn(run_id=uuid4().hex, question=str(i), answer="answer",
                           document_version_ids={"a"}, index_version_id="idx",
                           evidence_refs=[dict(document_version_id="a", chunk_id="chunk")])
        store.append_delivery(*ids, turn, {"chart": {"series": [i]}})
    assert store.load(*ids) == (turn,)
    history = service.list_turns(e.token, key, 0, 10)
    assert [h["chart"]["series"] for h in history] == [[0], [1]]
    with pytest.raises(LookupError):
        store.clear(str(other), str(key))
    with pytest.raises(LookupError):
        store.load(str(other), str(key))
    store.clear(*ids)
    assert not store.load(*ids)
