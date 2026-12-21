from uuid import UUID
import asyncio
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from ..streaming.answer_stream import AnswerStream

IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128,
                                             pattern=r"^[a-zA-Z0-9_.:-]+$")]

from ..dependencies import Services, Token
from ..schemas.answers import AnswerView, HistoryView
from ..schemas.conversations import ConversationView, Question

router = APIRouter(prefix="/conversations", tags=["对话"])


@router.post("", status_code=201)
def create(services: Services, token: Token) -> ConversationView:
    """创建属于当前用户的空对话。"""
    return services.conversations.create(token)


@router.get("")
def conversations(services: Services, token: Token, offset: int = Query(0, ge=0),
                  limit: int = Query(20, ge=1, le=100)) -> list[ConversationView]:
    """按最近活动时间分页。"""
    return services.conversations.list(token, offset, limit)


@router.get("/{key}/messages")
def history(key: UUID, services: Services, token: Token, offset: int = Query(0, ge=0),
            limit: int = Query(20, ge=1, le=100)) -> list[HistoryView]:
    """从最新轮次向前分页，页内按时间正序。"""
    return services.conversations.list_turns(token, key, offset, limit)


@router.post("/{key}/messages")
async def ask(key: UUID, body: Question, services: Services, token: Token, request: Request,
              idem: IdempotencyKey = None) -> AnswerView:
    """与流式问答共用调度，客户端离开后停止后续步骤。"""
    job = await services.scheduler.submit(token, key, body.question, idem)
    try:
        while not job.task.done():
            if await request.is_disconnected():
                raise TimeoutError
            job.check()
            await asyncio.wait([job.task], timeout=0.1)
        return job.task.result()
    finally:
        if not job.task.done():
            job.cancel()


@router.post("/{key}/messages/stream", response_class=AnswerStream, status_code=200,
             responses={200: {"content": {"text/event-stream": {}}}})
async def stream(key: UUID, body: Question, services: Services, token: Token,
                 idem: IdempotencyKey = None):
    """同源 POST 返回事件流，前端通过 fetch 消费。"""
    return AnswerStream(await services.scheduler.submit(token, key, body.question, idem))
