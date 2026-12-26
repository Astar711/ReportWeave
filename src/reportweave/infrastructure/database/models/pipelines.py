"""每条发布记录只指向一个已保存方案，回滚追加记录。"""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from ..base import Base


class Snapshot(Base):
    __tablename__ = "rag_profiles"
    __table_args__ = (UniqueConstraint("library_id","index_version","digest",name="uq_rag_snapshot"),)
    id: Mapped[UUID] = mapped_column(primary_key=True,default=uuid4)
    library_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_bases.id"))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())
    index_version: Mapped[str] = mapped_column(String)
    digest: Mapped[str] = mapped_column(String(64))
    config: Mapped[dict] = mapped_column(JSONB)


class Release(Base):
    __tablename__ = "rag_releases"
    id: Mapped[int] = mapped_column(BigInteger,primary_key=True)
    profile_id: Mapped[UUID] = mapped_column(ForeignKey("rag_profiles.id"))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())


class Build(Base):
    """任务 ID 同时是候选版本号。清单与两路表在同一个数据库事务提交。"""
    __tablename__ = "rag_builds"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    profile_id: Mapped[UUID] = mapped_column(ForeignKey("rag_profiles.id"))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status: Mapped[str] = mapped_column(String(20))
    documents: Mapped[list] = mapped_column(JSONB)
    progress: Mapped[int] = mapped_column(default=0)
    manifest: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[str | None] = mapped_column(String(80))


class ExperimentRecord(Base):
    __tablename__ = "rag_experiments"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    library_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_bases.id"))
    owner: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    kind: Mapped[str] = mapped_column(String(20))
    version: Mapped[str] = mapped_column(String)
    documents: Mapped[list] = mapped_column(JSONB)
    payload: Mapped[dict] = mapped_column(JSONB)
