"""每次运行独立的预算、协作式取消与只读检索重试。"""

import json
from typing import Literal
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from random import uniform
from threading import Event
from time import monotonic

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from reportweave.agent.runtime.state import RunContext, RunStatus
from reportweave.agent.tools.contracts import DeliverySearchInput
from reportweave.reliability import Fault, PartialSearch, TRANSIENT, allow_partial, classify


RowDelivery = Literal["auto", "off", "agent"]


class GuardPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)

    row_delivery: RowDelivery = "agent"
    reflection: Literal["off", "feedback", "revise", "independent"] = "revise"
    delivery_mode: Literal["legacy", "reference", "incremental", "render"] = "incremental"
    mode: Literal["fixed", "adaptive", "offload", "metered", "allocated", "guided"] = "allocated"
    execution: Literal["fixed", "sized", "elastic"] = "fixed"
    task_state: Literal["baseline", "fields", "scoped", "recover"] = "scoped"
    memory_input: Literal["current", "catalog", "direct", "adaptive"] = "current"
    history_search: Literal["full", "progressive"] = "progressive"
    memory_retrieval: Literal["dense", "hybrid", "diverse", "selective"] = "diverse"
    session_policy: Literal["legacy", "events", "state", "agent"] = "agent"
    memory_mode: Literal["classic", "layered", "episodic", "semantic"] = "episodic"
    evidence_view: Literal["full", "offload", "layered", "working"] = "offload"

    max_total_tokens: int = Field(default=150000, gt=0)
    max_cost_usd: float | None = Field(default=None, gt=0)
    attempt_timeout: float = Field(default=30, gt=0)
    max_search_attempts: int = Field(default=2, ge=1, le=10)
    allow_degraded_search: bool = True
    parallel_reads: bool = False
    max_provider_attempts: int = Field(default=2, ge=1, le=3)
    backoff_seconds: float = Field(default=0.2, ge=0)
    max_repairs: int = Field(default=2, ge=0, le=10)
    repeat_limit: int = Field(default=2, ge=2)

    @property
    def model_aware(self):
        return self.mode in ("metered", "allocated", "guided")

    @model_validator(mode="before")
    @classmethod
    def compatible_defaults(cls, data):
        # 按需展示依赖按号回读。保留旧视图、生命周期和状态对照的原始默认行为。
        if isinstance(data, dict) and (data.get("memory_mode", "episodic") not in ("episodic", "semantic")
                                      or data.get("task_state", "scoped") != "scoped"
                                      or data.get("session_policy", "agent") != "agent"):
            data = {"history_search": "full", **data}
        # 旧计量或交付协议没有分层视图，保留原投影。显式配置仍由下方校验。
        if isinstance(data, dict) and (data.get("mode", "allocated") != "allocated"
                                      or data.get("delivery_mode") in ("legacy", "reference")):
            data = {"evidence_view": "full", **data}
        # 单独回退旧协议时关闭反思，显式指定的不兼容组合仍交由下方校验。
        if isinstance(data, dict) and data.get("delivery_mode") in ("legacy", "reference"):
            return {"reflection": "off", **data}
        return data

    @model_validator(mode="after")
    def reflection_requires_submissions(self):
        if self.history_search == "progressive" and self.memory_mode not in ("episodic", "semantic"):
            raise ValueError("按需搜索要求可按轮回读的历史视图")
        if self.memory_input != "current" and (
            self.session_policy != "agent" or self.task_state != "scoped"
            or self.memory_mode not in ("episodic", "semantic")
        ):
            raise ValueError("结构化记忆输入要求 agent、scoped 和可回读的跨轮档案")
        if self.evidence_view != "full" and (self.mode != "allocated" or self.delivery_mode not in ("incremental", "render")):
            raise ValueError("分层视图需要 allocated 和证据会话")
        if self.execution != "fixed" and (self.mode != "allocated" or self.delivery_mode not in ("incremental", "render")):
            raise ValueError("自适应工具预算需要 allocated 计量和证据会话")
        if self.reflection != "off" and self.delivery_mode not in ("incremental", "render"):
            raise ValueError("反思需要 incremental 或 render 交付协议")
        return self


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
        self.tool_limit = context.max_tool_calls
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
        self.missing_channels: set[str] = set()
        self._warned_at: dict[str, int] = {}
        self.prepared = []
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
        if self.tool_calls + size > min(self.tool_limit, self.context.max_tool_calls):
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

    @staticmethod
    def tool_key(call: dict) -> str:
        args = call["args"]
        if call["name"] == "search_report_content":
            try:
                args = DeliverySearchInput.model_validate(args).model_dump(exclude={"delivery_policy"})
            except ValidationError:
                pass  # 由注册层返回统一的参数错误。
        return json.dumps([call["name"], args], sort_keys=True, ensure_ascii=False)

    def seen(self, call):
        return self.tool_key(call) in self._history

    def before_tool(self, call: dict) -> str:
        self.check()
        key = self.tool_key(call)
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
            from .checkpoint import active
            prepaid = bool(self.prepared)
            future = None
            if prepaid:
                expected, future = self.prepared.pop(0)
                if kwargs != expected:
                    raise RunStopped("failed", "批次参数不匹配")
            if journal := active.get():
                return journal.search(self, kwargs, lambda used, before: attempts(kwargs, used, before, future),
                                      prepaid=prepaid)
            return attempts(kwargs, 0, None, future)

        def attempts(kwargs, used, before, future):
            for index in range(used, self.policy.max_search_attempts):
                try:
                    with self.attempt():
                        if before:
                            before(index)
                            self.check()
                        self.search_attempts += 1
                        binding = allow_partial.set(self.policy.allow_degraded_search)
                        try:
                            chunks = future.result() if future is not None and index == 0 else service(**kwargs)
                        finally:
                            allow_partial.reset(binding)
                except RunStopped as stopped:
                    self.attempts.append(stopped.status)
                    raise
                except Exception as error:
                    cause = classify(error)
                    if cause not in TRANSIENT:
                        self.attempts.append("failed" if cause == Fault.UNKNOWN else cause.value)
                        if cause == Fault.ACCESS:
                            raise RunStopped("failed", "检索授权失效") from None
                        raise
                    self.attempts.append(cause.value)
                    if index + 1 >= self.policy.max_search_attempts:
                        raise
                    delay = uniform(0, min(5.0, self.policy.backoff_seconds * 2**index))
                    if delay >= self.check():
                        raise
                    self.token.wait(delay)
                    self.check()
                else:
                    if isinstance(chunks, PartialSearch):
                        self.missing_channels.update(chunks.missing)
                        self.attempts.append("degraded")
                    else:
                        self.attempts.append("ok")
                    return chunks

        return search
