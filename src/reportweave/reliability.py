"""按依赖实例隔离的连续故障保护。只传播有限原因码，不保存请求或异常正文。"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from threading import Lock
from time import monotonic

import psycopg
from sqlalchemy import exc as sql_errors


class Fault(StrEnum):
    TIMEOUT = "timeout"
    CONNECTION = "connection_error"
    BUSY = "rate_limited"
    UNAVAILABLE = "unavailable"
    OPEN = "circuit_open"
    ACCESS = "access"
    CONFIG = "provider_config"
    INVALID = "invalid_response"
    UNKNOWN = "unknown"


TRANSIENT = frozenset({Fault.TIMEOUT, Fault.CONNECTION, Fault.BUSY, Fault.UNAVAILABLE})


class DependencyError(RuntimeError):
    """安全的错误描述。是否允许重发还取决于请求有无送达。"""

    def __init__(self, message, fault=Fault.UNKNOWN):
        super().__init__(message)
        self.fault = fault


class CircuitOpen(DependencyError):
    def __init__(self):
        super().__init__("依赖暂不可用", Fault.OPEN)


def classify(exc: BaseException) -> Fault:
    if isinstance(exc, DependencyError):
        return exc.fault
    if isinstance(exc, PermissionError) or type(exc).__name__ in {"AuthenticationError", "AccessDenied"}:
        return Fault.ACCESS
    if isinstance(exc, (TimeoutError, sql_errors.TimeoutError)):
        return Fault.TIMEOUT
    if isinstance(exc, ConnectionError):
        return Fault.CONNECTION
    if isinstance(exc, sql_errors.DBAPIError):
        if exc.connection_invalidated:
            return Fault.CONNECTION
        return classify(exc.orig)
    if isinstance(exc, psycopg.Error):
        code = exc.sqlstate or ""
        if code == "57014":
            return Fault.TIMEOUT
        if code.startswith("08") or code in {"57P01", "57P02", "57P03"}:
            return Fault.CONNECTION
        if code in {"53300", "55P03", "40001", "40P01"}:
            return Fault.UNAVAILABLE
        if code.startswith("28") or code == "42501":
            return Fault.ACCESS
    # 未知异常、数据校验错误和业务拒绝不能触发降级。
    return Fault.UNKNOWN


class Circuit:
    """连续暂态错误开路，冷却后只放一个探测。旧请求不得关闭新一代熔断器。"""

    def __init__(self, threshold=3, cooldown=15.0, clock=monotonic):
        if threshold < 1 or cooldown <= 0:
            raise ValueError("熔断阈值与冷却时间必须为正")
        self.threshold, self.cooldown, self.clock = threshold, cooldown, clock
        self._lock = Lock()
        self._generation = self._failures = 0
        self._until = None
        self._probing = False

    @contextmanager
    def permit(self, *, cancelled=lambda: False):
        with self._lock:
            if self._until is not None:
                if self.clock() < self._until or self._probing:
                    raise CircuitOpen()
                self._probing = True
            generation = self._generation
        failed = None
        try:
            yield
            failed = False
        except BaseException as exc:
            if classify(exc) in TRANSIENT and not cancelled():
                failed = True
            raise
        finally:
            # 不在锁内执行 I/O。无关错误或取消仅释放探测权。
            with self._lock:
                if generation == self._generation:
                    self._probing = False
                    if failed is False:
                        self._failures = 0
                        self._until = None
                    elif failed:
                        self._failures += 1
                        if self._failures >= self.threshold:
                            self._generation += 1
                            self._until = self.clock() + self.cooldown


@dataclass(frozen=True)
class PartialSearch:
    """只在 Agent 的受控搜索路径返回。原始块依然由工具做范围校验。"""

    chunks: tuple
    missing: tuple[str, ...]

    def __len__(self):
        return len(self.chunks)


# 裸检索和工作台实验仍须按指定配置严格执行。
allow_partial = ContextVar("allow_partial", default=False)
