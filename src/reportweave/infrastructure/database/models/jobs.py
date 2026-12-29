"""跨进程调度记录，工作台任务临时保存提问，完成后由正式轮次接管。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import JSONB

from ..base import Base


class JobRecord(Base):
    """递增主键定义入队顺序，独立租约标识阻止旧执行者写回。"""

    __tablename__ = "chat_requests"
    __table_args__ = (
        UniqueConstraint("conversation_id", "key_hash"),
        Index("ix_chat_requests_trace_id", "trace_id"),
        Index("ix_chat_active", "status", "expires"),
        Index("ix_chat_rate", "user_id", "created_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("conversations.id"))
    key_hash: Mapped[str]
    digest: Mapped[str]
    trace_id: Mapped[str | None]
    attempted_run_id: Mapped[str | None]
    failure_code: Mapped[str | None]
    pending_question: Mapped[str | None]
    lease: Mapped[UUID]
    status: Mapped[str]
    expires: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    run_id: Mapped[str | None] = mapped_column(ForeignKey("conversation_turns.run_id", ondelete="SET NULL"))

    task_id: Mapped[UUID | None] = mapped_column(unique=True)
    cancel_requested: Mapped[bool] = mapped_column(server_default="false")
    last_seq: Mapped[int] = mapped_column(server_default="0")
    login_id: Mapped[UUID | None] = mapped_column(ForeignKey("auth_sessions.id"))
    attempt: Mapped[int] = mapped_column(server_default="1")
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    queue_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recover_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checkpoint: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    spend: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class JobProgress(Base):
    """清理事件不会重置游标。"""

    __tablename__ = "chat_task_events"
    __table_args__ = (Index("ix_chat_events_age", "created_at"),)
    request_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("chat_requests.id", ondelete="CASCADE"), primary_key=True)
    seq: Mapped[int] = mapped_column(primary_key=True)
    stage: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
