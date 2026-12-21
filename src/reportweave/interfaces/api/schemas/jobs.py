"""工作台任务的公开契约。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from .answers import AnswerView
from .conversations import Question


class NewTask(Question):
    """归属由服务端根据会话和登录身份确定。"""

    conversation_id: UUID


class JobSummary(BaseModel):
    """侧栏不含正文或事件。"""

    task_id: UUID
    conversation_id: UUID
    status: Literal["queued", "running", "cancelling", "cancelled", "completed", "failed", "timed_out"]


class TaskView(JobSummary):
    """运行时恢复本人的提问，交付后从授权轮次读取。"""

    question: str | None = None
    failure_hint: str | None = None
    last_seq: int
    result: AnswerView | None = None
