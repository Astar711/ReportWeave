from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field
from reportweave.domain.calculations import Calculation, PointSource
from reportweave.domain.answers import Citation, Fact


class ReviewView(BaseModel):
    """待核验内容独立展示。"""

    reason: str
    report_year: int
    document_version_id: str
    chunk_id: str
    text: str
    pages: list[int]


class AnswerView(BaseModel):
    """实时交付和历史回放共用白名单。"""

    run_id: str
    conversation_id: UUID
    status: Literal["completed", "pending_review"]
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    table: list[Fact] = Field(default_factory=list)
    chart: dict | None = None
    facts: list[Fact] = Field(default_factory=list)
    computation_records: list[Calculation] = Field(default_factory=list)
    point_sources: list[list[PointSource]] = Field(default_factory=list)
    calculations: list[str] = Field(default_factory=list)
    pending_review: list[ReviewView] = Field(default_factory=list)


class HistoryView(AnswerView):
    """问答历史额外返回问题和提交时间。"""

    question: str
    created_at: datetime
