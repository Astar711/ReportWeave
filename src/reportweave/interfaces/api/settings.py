import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ApiSettings:
    """默认仅允许本机同源；HTTPS 部署强制 Secure。"""

    origin: str = "http://127.0.0.1:8000"
    login_limit: int = 10
    capacity: int = 8
    user_parallel: int = 2
    chat_rate: int = 10
    queue_size: int = 4
    backlog: int = 32
    queue_timeout: float = 30
    chat_timeout: float = 120
    lease_seconds: float = 15
    event_retention: int = 86400
    recovery_seconds: float = 45
    max_attempts: int = 3

    def __post_init__(self):
        """禁止在外部明文站点传送登录凭证。"""
        from urllib.parse import urlsplit
        import math
        if any(not math.isfinite(x) or x <= 0 for x in (
                self.capacity, self.user_parallel, self.chat_rate, self.queue_size,
                self.backlog, self.event_retention, self.chat_timeout, self.queue_timeout, self.lease_seconds,
                self.recovery_seconds, self.max_attempts)):
            raise ValueError("问答配额与时间必须为正数")
        url = urlsplit(self.origin)
        if (not url.hostname or url.path or url.query or url.fragment or url.username is not None
                or not (url.scheme == "https" or
                        (url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost")))):
            raise ValueError("请指定完整的可信 HTTPS 来源或本地开发来源")

    @classmethod
    def load(cls):
        """部署时显式指定浏览器同源地址，不自动信任 Host。"""
        values = {name: type(default)(os.environ["RW_API_" + name.upper()])
                  for name, default in vars(cls()).items() if "RW_API_" + name.upper() in os.environ}
        return cls(**values)

    @property
    def secure(self):
        """同源 HTTPS 部署使用 Secure Cookie。"""
        return self.origin.startswith("https://")
