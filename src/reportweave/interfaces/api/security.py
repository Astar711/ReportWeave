from collections import OrderedDict, deque
from threading import Lock
from time import monotonic

from fastapi import Header, HTTPException, Request, Response

COOKIE = "rw_session"


def check_write(request: Request, x_requested_with: str = Header(default="")):
    """写请求只接受同源 JSON 客户端的显式自定义头，拒绝跨站表单。"""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if (request.headers.get("origin") != request.app.state.settings.origin
                or x_requested_with != "ReportWeave"):
            raise HTTPException(403, "请求来源校验失败")


def set_cookie(response: Response, token: str, secure: bool, seconds: int):
    """凭证仅经 HttpOnly Cookie 交付，不写入 JSON。"""
    response.set_cookie(COOKIE, token, max_age=seconds, path="/", secure=secure,
                        httponly=True, samesite="strict")


class LoginLimiter:
    """单进程按来源限制每分钟登录尝试，地址表有界。"""

    def __init__(self, limit: int):
        """计数器仅存在于当前应用生命周期。"""
        self.limit, self.lock, self.buckets = limit, Lock(), OrderedDict()

    def check(self, address: str):
        """在昂贵的密码校验之前占用名额，包含并发尝试。"""
        with self.lock:
            now = monotonic()
            bucket = self.buckets.setdefault(address, deque())
            self.buckets.move_to_end(address)
            if len(self.buckets) > 4096:
                self.buckets.popitem(last=False)
            while bucket and bucket[0] <= now - 60:
                bucket.popleft()
            if len(bucket) >= self.limit:
                raise HTTPException(429, "登录尝试过于频繁")
            bucket.append(now)
