from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field
from .base import Input


class Question(Input):
    """单轮输入。"""

    question: str = Field(min_length=1, max_length=8000, pattern=r"\S")


class ConversationView(BaseModel):
    """不公开用户 ID 或历史摘要。"""

    id: UUID
    title: str
    updated_at: datetime
