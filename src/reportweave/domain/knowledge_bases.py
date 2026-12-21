from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class KnowledgeBaseStatus(StrEnum):
    """归档知识库不参与授权解析。"""

    ACTIVE = "active"
    ARCHIVED = "archived"


class KnowledgeBase(BaseModel):
    """离开数据库会话后仍可使用的只读业务快照。"""

    model_config = ConfigDict(from_attributes=True, frozen=True)
    id: UUID
    created_at: datetime
    updated_at: datetime
    name: str
    description: str
    created_by: UUID
    status: KnowledgeBaseStatus
