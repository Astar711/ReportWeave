"""后台任务的受理、重连和显式停止。"""

from uuid import UUID

from fastapi import APIRouter, Header, Query
from fastapi.responses import StreamingResponse

from ..dependencies import Jobs, Progress, Token
from ..streaming.progress_stream import progress_events
from ..schemas.jobs import JobSummary, NewTask, TaskView

router = APIRouter(prefix="/chat-tasks", tags=["后台问答"])


@router.post("", status_code=202)
async def create(body: NewTask, jobs: Jobs, token: Token,
                 idem: str = Header(alias="Idempotency-Key", min_length=1, max_length=128,
                                    pattern=r"^[a-zA-Z0-9_.:-]+$")) -> TaskView:
    """同一会话中用相同键确认受理，不能更换问题。"""
    return await jobs.submit_job(token, body.conversation_id, body.question, idem)


@router.get("")
def latest(conversation_id: UUID, jobs: Jobs, token: Token) -> TaskView:
    """浏览器刷新时找回最近一次提交。"""
    return jobs.find_latest_job(token, conversation_id)


@router.get("/summary")
def summaries(jobs: Jobs, token: Token,
              conversation_id: list[UUID] = Query(min_length=1, max_length=100)) -> list[JobSummary]:
    """批量获取侧栏任务摘要，避免为每个会话保持一条订阅。"""
    return jobs.list_summaries(token, conversation_id)


@router.get("/{task_id}")
def detail(task_id: UUID, jobs: Jobs, token: Token) -> TaskView:
    """按任务标识取状态或已授权结果。"""
    return jobs.get_job(token, task_id)


@router.post("/{task_id}/cancel")
def cancel(task_id: UUID, jobs: Jobs, token: Token) -> TaskView:
    """请求停止，尚未退出的执行者仍占名额。"""
    return jobs.request_cancellation(token, task_id)


@router.get("/{task_id}/events", response_class=StreamingResponse,
            responses={200: {"content": {"text/event-stream": {}}}})
def subscribe(task_id: UUID, progress: Progress, token: Token, after: int = Query(0, ge=0)):
    """发送响应头前校验归属，支持按序号补发。"""
    from reportweave.observability.tracing import span
    with span("progress.subscribe"):
        first = progress.read_after(token, task_id, after=after)
    return StreamingResponse(progress_events(progress, token, task_id, after, first),
                             media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})
