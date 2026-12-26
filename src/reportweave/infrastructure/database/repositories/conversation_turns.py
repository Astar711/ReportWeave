from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from reportweave.agent.memory.session import SessionTurn
from ..models.conversations import ConversationTurn


from .conversations import ConversationRepository


class TurnRepository:
    """问答轮次、历史可见性过滤与分页。"""

    def __init__(self, session: Session):
        """会话归属校验和历史读写使用同一个事务。"""
        self.s = session
        self.conversations = ConversationRepository(session)

    def recent(self, owner: UUID, key: UUID, limit: int, offset: int = 0, *, scope=None):
        """先过滤授权再分页，返回最近一页并按提交顺序排列。"""
        self.conversations.owned(owner, key)
        query = select(ConversationTurn).filter_by(conversation_id=key)
        if scope is not None:
            visible = [r.document_version_id for r in scope.reports]
            query = query.where(ConversationTurn.index_version_id == scope.index_version_id,
                                ConversationTurn.document_version_ids.contained_by(visible))
        return self.s.scalars(query.order_by(ConversationTurn.id.desc()).offset(offset).limit(limit)).all()[::-1]

    def memory_window(self, owner: UUID, key: UUID, limit: int):
        """滚动档案之外只补仍有效的两个常驻来源；权限仍由执行器逐轮复核。"""
        from sqlalchemy.orm import aliased

        window = self.recent(owner, key, limit)
        if len(window) < limit:
            return window
        prior = ConversationTurn
        edit = aliased(ConversationTurn)
        removed = select(edit.id).where(
            edit.conversation_id == key, edit.id > prior.id,
            edit.memory["removed"].astext == prior.run_id,
        ).correlate(prior).exists()
        active = select(prior).where(
            prior.conversation_id == key, prior.memory["quote"].astext != "", ~removed,
        ).order_by(prior.id.desc()).limit(2)
        pins = self.s.scalars(active).all()
        return [r for r in reversed(pins) if r.id < window[0].id] + window

    def append(self, owner: UUID, key: UUID, turn: SessionTurn, delivery: dict):
        """历史、证据与结构化结果共同提交，失败时连同更新时间一起回滚。"""
        row = self.conversations.owned(owner, key, lock=True)
        data = turn.model_dump(mode="json", exclude={"created_at"})
        self.s.add(ConversationTurn(**data, conversation_id=key, delivery=delivery, created_at=turn.created_at))
        row.updated_at = func.clock_timestamp()
        self.s.flush()

    def clear(self, owner: UUID, key: UUID):
        """内部存储协议，仅清理已确认归属的会话。"""
        self.conversations.owned(owner, key, lock=True)
        self.s.execute(delete(ConversationTurn).filter_by(conversation_id=key))
