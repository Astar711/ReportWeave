"""仅发布阶段名和业务交付，不直接序列化 Agent 内部事件。"""

import asyncio
from time import monotonic

from fastapi.responses import StreamingResponse

from reportweave.domain.access import AccessDenied
from reportweave.domain.auth import AuthenticationError
from ..schemas.answers import AnswerView
from .sse import frame


async def events(job):
    """心跳保持连接可观察，终态与进度使用不同通道。"""
    yield frame("queued", {"request_id": job.number})
    heartbeat = monotonic() + 10
    try:
        while not job.task.done():
            job.check()
            if not job.progress.empty():
                yield frame("progress", {"stage": job.progress.get_nowait()})
            if monotonic() >= heartbeat:
                yield ": heartbeat\n\n"
                heartbeat = monotonic() + 10
            await asyncio.wait([job.task], timeout=0.1)
        answer = AnswerView.model_validate(job.task.result())
        yield frame("final", answer.model_dump(mode="json"))
    except TimeoutError:
        job.cancel()
        yield frame("error", {"code": "timeout"})
    except (AccessDenied, AuthenticationError):
        yield frame("error", {"code": "denied"})
    except Exception:
        yield frame("error", {"code": "unavailable"})


class AnswerStream(StreamingResponse):
    """ASGI 断连可能发生在发送响应头或任意一次写入期间。"""

    def __init__(self, job):
        """禁止反向代理缓冲进度。"""
        self.job = job
        super().__init__(events(job), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    async def __call__(self, scope, receive, send):
        """覆盖连接完整生命周期，生成器未开始迭代也能取消。"""
        try:
            await super().__call__(scope, receive, send)
        finally:
            if not self.job.task.done():
                self.job.cancel()
