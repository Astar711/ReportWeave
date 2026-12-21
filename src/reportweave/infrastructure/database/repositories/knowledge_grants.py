from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..models import KnowledgeBaseModel as KB
from ..models.access import KnowledgeBaseGrantModel as Grant


class KnowledgeGrantRepository:
    """知识库读取权和归档过滤。"""

    def __init__(self, session: Session):
        """授权变更与管理员验证共用事务。"""
        self.session = session

    def libraries(self, user_id: UUID) -> frozenset[UUID]:
        """归档后即使授权记录保留也不再返回。"""
        query = select(Grant.knowledge_base_id).join(KB).where(Grant.user_id == user_id, KB.status == "active")
        return frozenset(self.session.scalars(query))

    def set_grant(self, user_id: UUID, kb_id: UUID, actor: UUID, enabled: bool) -> None:
        """重复授权保留首次授予人和时间。"""
        key = dict(user_id=user_id, knowledge_base_id=kb_id)
        if enabled:
            self.session.execute(insert(Grant).values(**key, granted_by=actor).on_conflict_do_nothing())
        else:
            self.session.execute(delete(Grant).filter_by(**key))
