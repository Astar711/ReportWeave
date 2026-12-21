import asyncio
from time import monotonic

from reportweave.domain.access import AccessDenied
from reportweave.domain.auth import AuthenticationError
from .sse import frame


async def progress_events(replay, token, task_id, after, page):
    """每轮短事务复核身份。断开只结束观察，终态提示客户端重新鉴权取结果。"""
    heartbeat = monotonic() + 10
    try:
        while True:
            view, gap, events = page
            if gap:
                after = view["last_seq"]
                yield frame("reset", {"seq": after})
            else:
                for event in events:
                    after = event["seq"]
                    yield f"id: {after}\n" + frame("progress", event)
            if after == view["last_seq"]:
                if view["status"] not in ("queued", "running", "cancelling"):
                    yield frame("end", {"status": view["status"]})
                    return
                if monotonic() >= heartbeat:
                    yield ": heartbeat\n\n"
                    heartbeat = monotonic() + 10
                await asyncio.sleep(0.5)
            page = await asyncio.to_thread(replay.read_after, token, task_id, after=after)
    except (AccessDenied, AuthenticationError, LookupError):
        yield frame("error", {"code": "denied"})
    except Exception:
        yield frame("error", {"code": "unavailable"})
