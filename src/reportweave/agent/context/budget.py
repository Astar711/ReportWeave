"""计算单次模型请求的输入预算。消息取舍和压缩由上下文构建器负责。"""

import json
from collections.abc import Sequence
from typing import Protocol, Self

import tiktoken
from langchain_core.messages import BaseMessage, convert_to_openai_messages
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ContextBudget(BaseModel):
    """所有容量均以 Token 为单位。输出预留需与实际生成参数配合。"""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    context_window: int = Field(gt=0)
    reserved_output: int = Field(gt=0)
    safety_margin: int = Field(ge=0)
    input_limit: int | None = Field(default=None, gt=0)

    @property
    def max_input_tokens(self) -> int:
        # 供应商独立的输入上限也要留出计数误差，但不重复扣除输出。
        capacity = self.context_window - self.reserved_output
        if self.input_limit is not None:
            capacity = min(capacity, self.input_limit)
        return capacity - self.safety_margin

    @model_validator(mode="after")
    def validate_capacity(self) -> Self:
        if self.max_input_tokens <= 0:
            raise ValueError("扣除输出预留和安全余量后必须有可用输入空间")
        return self


class TokenCounter(Protocol):
    """一次统计完整请求，包含消息模板和工具定义，避免调用方重复扣减。"""

    @property
    def is_estimated(self) -> bool: ...

    def count_request(self, messages: Sequence[BaseMessage], tools: Sequence[BaseTool]) -> int: ...


class TiktokenCounter:
    """以紧凑 JSON 近似聊天请求，实际模型模板和分词方式可能不同。"""

    is_estimated = True

    def __init__(self, encoding_name: str = "cl100k_base"):
        self.encoding = tiktoken.get_encoding(encoding_name)

    def count_request(self, messages: Sequence[BaseMessage], tools: Sequence[BaseTool]) -> int:
        payload = {"messages": convert_to_openai_messages(list(messages))}
        if tools:
            payload["tools"] = [convert_to_openai_tool(tool) for tool in tools]
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        # 年报原文中即使出现特殊标记，也按普通文本计数。
        return len(self.encoding.encode_ordinary(text))


class ContextOverflowError(ValueError):
    """必需内容依然超限，调用方应在发出模型请求前停止。"""


class BudgetReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    max_input_tokens: int = Field(gt=0)
    used_tokens: int = Field(ge=0)
    is_estimated: bool
    expected_growth: int = Field(default=0, ge=0)

    @property
    def remaining_tokens(self) -> int:
        return max(0, self.max_input_tokens - self.used_tokens)

    @property
    def overflow_tokens(self) -> int:
        return max(0, self.used_tokens - self.max_input_tokens)

    @property
    def projected_overflow_tokens(self) -> int:
        """预测下一轮压力，仅计入尚未出现在消息中的增量。"""
        return max(0, self.used_tokens + self.expected_growth - self.max_input_tokens)

    def require_fit(self) -> None:
        """仅对最终候选请求强制检查，完整历史过长时先让构建器尝试精简。"""
        if self.overflow_tokens:
            raise ContextOverflowError(f"输入超出预算 {self.overflow_tokens} Token")


def measure_budget(
    messages: Sequence[BaseMessage],
    *,
    budget: ContextBudget,
    counter: TokenCounter,
    tools: Sequence[BaseTool] = (),
    expected_growth: int = 0,
) -> BudgetReport:
    """不改变消息历史。工具返回后用实际消息重算，不能重复预留已收到的结果。"""
    return BudgetReport(
        max_input_tokens=budget.max_input_tokens,
        used_tokens=counter.count_request(messages, tools),
        is_estimated=counter.is_estimated,
        expected_growth=expected_growth,
    )
