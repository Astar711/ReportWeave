from uuid import UUID

from reportweave.agent.memory.session import SessionTurn
from .connection import Database
from .repositories.conversation_turns import TurnRepository


def _snapshot(rows, *, vectors=False):
    # memory_vector 在数据库内做排序，快照不带整批向量。
    return tuple(SessionTurn.model_validate(
        {name: getattr(row, name) for name in SessionTurn.model_fields if vectors or name != "memory_vector"}
    ) for row in rows)


class PostgresSessionStore:
    """请求级适配器，读取有界历史，写入交给带有本次登录的提交函数。"""

    def __init__(self, db: Database, commit, max_turns: int = 100):
        """提交回调只在请求内存在。"""
        self.db, self.commit, self.max_turns = db, commit, max_turns

    def load(self, caller_id: str, session_id: str) -> tuple[SessionTurn, ...]:
        """返回脱离 ORM 的快照，TurnExecutor 按最新范围过滤后才组装上下文。"""
        with self.db.sessions() as s:
            rows = TurnRepository(s).memory_window(UUID(caller_id), UUID(session_id), self.max_turns)
            return _snapshot(rows)

    def load_lifecycle(self, caller_id, session_id):
        """Augment the ordinary window with older edit sources and invalidations only."""
        from sqlalchemy import select, or_
        from .models.conversations import ConversationTurn as T

        with self.db.sessions() as s:
            key = UUID(session_id)
            rows = TurnRepository(s).recent(UUID(caller_id), key, self.max_turns)
            if not rows or len(rows) < self.max_turns:
                return _snapshot(rows)
            # Follow at most one level of field references, always within the owned conversation.
            state = (rows[-1].memory or {}).get("state") or {}
            origins = list(state.get("sources", {}).values())
            query = select(T).where(T.conversation_id == key, T.id < rows[0].id, or_(
                T.run_id.in_(origins),
                T.memory["quote"].astext != "", T.memory["removed"].astext.is_not(None),
                T.memory["event"]["expired"].astext != "[]")).order_by(T.id)
            return _snapshot([*s.scalars(query), *rows])

    def recall(self, caller_id, session_id, scope, *, number=None, vector=None, hybrid_query=None, blocked=()):
        """先限定归属、索引、授权和未撤销来源，再精确定位或取全档案 top 5。"""
        from sqlalchemy import select, text
        from sqlalchemy.orm import aliased
        from .models.conversations import Conversation, ConversationTurn as T

        if hybrid_query is None and (number is None) == (vector is None):
            raise ValueError("指定轮号或语义向量之一")
        edit = aliased(T)
        retired = select(edit.id).where(
            edit.conversation_id == T.conversation_id, edit.id > T.id,
            edit.memory["removed"].astext == T.run_id, edit.memory["retire"].as_boolean(),
        ).correlate(T).exists()
        query = select(T).join(Conversation).where(
            Conversation.user_id == UUID(caller_id), Conversation.id == UUID(session_id),
            T.index_version_id == scope.index_version_id,
            T.document_version_ids.contained_by([r.document_version_id for r in scope.reports]),
            T.memory["number"].as_integer().is_not(None), ~retired,
        )
        if hybrid_query is not None:
            from sqlalchemy import func, Text
            from sqlalchemy.dialects.postgresql import array
            from sqlalchemy.orm import undefer
            from reportweave.agent.memory.retrieval import POOL, lexical
            if blocked:
                # Expiry and known invalid parents must be excluded before candidate truncation.
                invalid = T.memory["event"]["depends"].has_any(array(list(blocked), type_=Text))
                query = query.where(T.run_id.not_in(blocked), ~func.coalesce(invalid, False))
            with self.db.sessions() as s:
                # No extra global index. Fetch short projections only for the scoped BM25 scan.
                docs = query.with_only_columns(T.run_id,func.left(T.question,512),
                                               func.left(T.answer,240)).order_by(T.id.desc())
                sparse = lexical(hybrid_query, s.execute(docs))
                dense = []
                if vector:
                    ranked = query.with_only_columns(T.run_id).where(T.memory_vector.is_not(None)).order_by(
                        text("CAST(conversation_turns.memory_vector AS vector) <=> CAST(:embedding AS vector)"),
                        T.id.desc()).limit(POOL)
                    dense = list(s.scalars(ranked,{"embedding":vector}))
                selected = query.where(T.run_id.in_(set(dense+sparse))).options(undefer(T.memory_vector))
                return dense,sparse,_snapshot(s.scalars(selected),vectors=True)
        if number is not None:
            query = query.where(T.memory["number"].as_integer() == number).order_by(T.id.desc()).limit(1)
        else:
            query = query.where(T.memory_vector.is_not(None)).order_by(
                text("CAST(conversation_turns.memory_vector AS vector) <=> CAST(:embedding AS vector)"),
                T.id.desc()).limit(5).params(embedding=vector)
        with self.db.sessions() as s:
            return _snapshot(s.scalars(query))

    def comparison_facts(self, caller_id, session_id, scope, ids):
        """仅读选定轮次的已交付 facts，无需拷贝金额到焦点、向量或另一份记忆表。"""
        from sqlalchemy import select
        from .models.conversations import Conversation, ConversationTurn as T

        if not 1 <= len(ids) <= 2:
            return {}
        query = select(T.run_id, T.delivery["facts"], T.delivery["pending_review"]).join(Conversation).where(
            Conversation.user_id == UUID(caller_id), Conversation.id == UUID(session_id),
            T.run_id.in_(ids), T.index_version_id == scope.index_version_id,
            T.document_version_ids.contained_by([r.document_version_id for r in scope.reports]))
        with self.db.sessions() as s:
            return {rid: facts for rid, facts, pending in s.execute(query)
                    if not pending and isinstance(facts, list)}

    def rank_memory(self, caller_id, session_id, ids, vector):
        """仅对当前会话已授权轮次做精确余弦排序，不加载整批向量。"""
        from sqlalchemy import text

        with self.db.sessions() as s:
            return s.scalars(text("""
                SELECT t.run_id FROM conversation_turns t JOIN conversations c ON c.id=t.conversation_id
                WHERE c.user_id=:owner AND c.id=:sid AND t.run_id = ANY(:ids)
                  AND t.memory_vector IS NOT NULL
                ORDER BY CAST(t.memory_vector AS vector) <=> CAST(:query AS vector), t.id DESC LIMIT 5
            """), dict(owner=UUID(caller_id), sid=UUID(session_id), ids=ids, query=vector)).all()

    def append(self, caller_id: str, session_id: str, turn: SessionTurn):
        """兼容基础 SessionStore 的纯文本交付。"""
        self.commit(caller_id, session_id, turn, None)

    def append_delivery(self, caller_id, session_id, turn, delivery):
        """结构化回答与轮次不可分开落库。"""
        self.commit(caller_id, session_id, turn, delivery)

    def clear(self, caller_id: str, session_id: str):
        """内部清理，不作为公开 HTTP 接口。"""
        with self.db.sessions.begin() as s:
            TurnRepository(s).clear(UUID(caller_id), UUID(session_id))
