"""对话元数据和一次性交付的问答轮次。"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base


class Conversation(Base):
    """对话归属不可由客户端修改，默认标题不包含资料信息。"""

    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_owner", "user_id", "updated_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(120), default="新对话")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConversationTurn(Base):
    """授权来源和可展示交付数据与正文同一行提交。"""

    __tablename__ = "conversation_turns"
    __table_args__ = (Index("ix_turn_order", "conversation_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("conversations.id"))
    run_id: Mapped[str] = mapped_column(unique=True)
    question: Mapped[str]
    answer: Mapped[str]
    index_version_id: Mapped[str]
    document_version_ids: Mapped[list[str]] = mapped_column(JSONB)
    evidence_refs: Mapped[list[dict]] = mapped_column(JSONB)
    memory: Mapped[dict | None] = mapped_column(JSONB)
    memory_vector: Mapped[str | None] = mapped_column(Text, deferred=True)
    delivery: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
