"""同步中间件。用上下文管理器包围一次运行、模型调用或工具调用。"""

from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass
from typing import Literal, Protocol

from langchain_core.messages import AIMessage, ToolMessage

from reportweave.agent.runtime.state import RunState


@dataclass(frozen=True)
class ContextStats:
    """模型输入的脱敏统计，不向事件传递消息正文。"""

    original_tokens: int
    used_tokens: int
    is_estimated: bool
    removed_groups: int
    deduplicated_hits: int


@dataclass
class Invocation:
    """单次调用的上下文。执行结束后，中间件可读取返回值。"""

    kind: Literal["run", "model", "tool"]
    run_id: str
    round_number: int | None = None
    tool_call_id: str | None = None
    tool_name: str | None = None
    attempts: tuple[str, ...] = ()
    result: RunState | AIMessage | ToolMessage | None = None
    context_stats: ContextStats | None = None


class Middleware(Protocol):
    def __call__(self, call: Invocation) -> AbstractContextManager[None]: ...


@contextmanager
def intercept(chain: Sequence[Middleware], call: Invocation) -> Iterator[None]:
    """按注册顺序进入，逆序退出。异常也会经过已进入的中间件。"""
    with ExitStack() as stack:
        for middleware in chain:
            stack.enter_context(middleware(call))
        yield
