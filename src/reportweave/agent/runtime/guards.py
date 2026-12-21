"""每次运行独立的预算、协作式取消与只读检索重试。"""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from random import uniform
from threading import Event
from time import monotonic

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from reportweave.agent.runtime.state import RunContext, RunStatus
from reportweave.agent.tools.contracts import SearchReportInput


class GuardPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)

    attempt_timeout: float = Field(default=30, gt=0)
    max_search_attempts: int = Field(default=2, ge=1, le=10)
    backoff_seconds: float = Field(default=0.2, ge=0)
    max_repairs: int = Field(default=2, ge=0, le=10)
    repeat_limit: int = Field(default=2, ge=2)


class CancellationToken:
    """调用方可从其他线程取消；等待退避时也能立即唤醒。"""

    def __init__(self):
        self._signal = Event()

    def cancel(self) -> None:
        self._signal.set()

    def cancelled(self) -> bool:
        return self._signal.is_set()

    def wait(self, seconds: float) -> bool:
        return self._signal.wait(seconds)


class RunStopped(Exception):
    def __init__(self, status: RunStatus, reason: str):
        super().__init__(reason)
        self.status = status


@dataclass(frozen=True)
class CallControl:
    """同步服务适配器可读取剩余时间及取消信号，传给实际客户端。"""

    deadline: float
    token: CancellationToken

    def remaining(self) -> float:
        return max(0.0, self.deadline - monotonic())


current_control: ContextVar[CallControl | None] = ContextVar("reportweave_control", default=None)


class RunGuards:
    def __init__(self, context: RunContext, policy: GuardPolicy, token: CancellationToken):
        self.context = context
        self.policy = policy
        self.token = token
        self.deadline = monotonic() + context.timeout_seconds
        # API 的排队与提取耗时也计入端到端预算，CLI 保留原有时限。
        if parent := current_control.get():
            self.deadline = min(self.deadline, parent.deadline)
        self.repairs = 0
        self._repair_signatures: set[tuple] = set()
        self.model_calls = self.tool_calls = self.search_attempts = 0
        self.attempts: list[str] = []
        self._warned_at: dict[str, int] = {}
        self._history: dict[str, tuple[str, int]] = {}

    def check(self) -> float:
        if self.token.cancelled():
            raise RunStopped("cancelled", "用户取消运行")
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise RunStopped("timed_out", "运行超时")
        return remaining

    def check_model(self) -> None:
        self.check()
        if self.model_calls >= self.context.max_model_calls:
            raise RunStopped("budget_exhausted", "模型调用预算已耗尽")

    def before_repair(self, signature: tuple) -> None:
        self.check_model()
        if self.repairs >= self.policy.max_repairs:
            raise RunStopped("budget_exhausted", "补查次数已耗尽")
        if signature in self._repair_signatures:
            raise RunStopped("failed", "补查未取得新证据或解决缺项")
        self._repair_signatures.add(signature)
        self.repairs += 1

    def check_batch(self, size: int) -> None:
        self.check_model()  # 必须留出下一轮模型调用以解释结果。
        if self.tool_calls + size > self.context.max_tool_calls:
            raise RunStopped("budget_exhausted", "剩余工具预算不足以执行本轮请求")

    @contextmanager
    def attempt(self) -> Iterator[None]:
        """限制合作式下游的时间窗口。同步调用返回后再次检查，拒绝迟到结果。"""
        self.check()
        control = CallControl(min(self.deadline, monotonic() + self.policy.attempt_timeout), self.token)
        binding = current_control.set(control)
        try:
            yield
        finally:
            current_control.reset(binding)
            self.check()
        if not control.remaining():
            raise TimeoutError

    def before_tool(self, call: dict) -> str:
        self.check()
        args = call["args"]
        if call["name"] == "search_report_content":
            try:
                args = SearchReportInput.model_validate(args).model_dump()
            except ValidationError:
                pass  # 由注册层返回统一的参数错误。
        key = json.dumps([call["name"], args], sort_keys=True, ensure_ascii=False)
        # 同批请求尚未看到反馈，只有后续轮次再次提交才停止。
        if key in self._warned_at and self._warned_at[key] < self.model_calls:
            raise RunStopped("failed", "重复工具请求未产生新结果")
        self.tool_calls += 1
        self.attempts = []
        return key

    def warn_repetition(self, key: str) -> bool:
        _, count = self._history.get(key, ("", 0))
        if count >= self.policy.repeat_limit:
            self._warned_at[key] = self.model_calls
            return True
        return False

    def record_result(self, key: str, content: str) -> None:
        previous, count = self._history.get(key, ("", 0))
        digest = sha256(content.encode()).hexdigest()
        if digest != previous:
            # 按规范化请求独立跟踪，避免 A、B 交替时绕过重复保护。
            count = 0
        self._history[key] = digest, count + 1

    def wrap_search(self, service):
        """在工具把异常转为 JSON 前重试。每个逻辑请求只返回一次。"""
        def search(**kwargs):
            for index in range(self.policy.max_search_attempts):
                try:
                    with self.attempt():
                        self.search_attempts += 1
                        chunks = service(**kwargs)
                except (TimeoutError, ConnectionError) as error:
                    self.attempts.append("timeout" if isinstance(error, TimeoutError) else "connection_error")
                    if index + 1 >= self.policy.max_search_attempts:
                        raise
                    delay = uniform(0, min(5.0, self.policy.backoff_seconds * 2**index))
                    if delay >= self.check():
                        raise
                    self.token.wait(delay)
                    self.check()
                except RunStopped as stopped:
                    self.attempts.append(stopped.status)
                    raise
                except Exception:
                    self.attempts.append("failed")
                    raise
                else:
                    self.attempts.append("ok")
                    return chunks

        return search
