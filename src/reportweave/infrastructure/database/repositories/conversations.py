from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.conversations import Conversation


class ConversationRepository:
    """所有操作同时绑定登录用户与会话，隐藏他人会话是否存在。"""

    def __init__(self, session: Session):
        """使用外层短事务。"""
        self.s = session

    def create(self, owner: UUID) -> Conversation:
        """只使用服务器生成的 ID 和固定安全标题。"""
        row = Conversation(user_id=owner)
        self.s.add(row)
        self.s.flush()
        return row

    def owned(self, owner: UUID, key: UUID, *, lock=False) -> Conversation:
        """追加时锁定对话行，确保同一会话内写入顺序。"""
        query = select(Conversation).filter_by(id=key, user_id=owner)
        row = self.s.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise LookupError("对话不可用")
        return row

    def list(self, owner: UUID, offset: int, limit: int):
        """按最近提交顺序分页，不回显可能已撤权的首问。"""
        query = select(Conversation).filter_by(user_id=owner).order_by(
            Conversation.updated_at.desc(), Conversation.id)
        return self.s.scalars(query.offset(offset).limit(limit)).all()
