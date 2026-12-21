from uuid import UUID

from pydantic import BaseModel, Field
from reportweave.domain.knowledge_bases import KnowledgeBaseStatus
from .base import Input


class Library(Input):
    """仅允许编辑知识库的名称与说明。"""

    name: str = Field(min_length=1, max_length=150)
    description: str = Field(default="", max_length=2000)


class LibraryOption(BaseModel):
    """授权选择器只需要标识和名称。"""

    id: UUID
    name: str


class LibraryDetail(LibraryOption):
    """管理目录额外提供说明和归档状态。"""

    description: str
    status: KnowledgeBaseStatus
