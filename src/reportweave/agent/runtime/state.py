"""定义一次 Agent 运行的服务端条件和执行状态。"""

from typing import Annotated, Literal, Self
from os import getenv

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
RunStatus = Literal["pending", "running", "completed", "failed", "cancelled", "budget_exhausted", "timed_out"]


def configured_tool_limit() -> int:
    """只读取服务部署参数，客户端和模型均不能修改硬额度。"""
    value = int(getenv("RW_MAX_TOOL_CALLS", "16"))
    if value < 0:
        raise ValueError("RW_MAX_TOOL_CALLS 不能为负")
    return value


class RunContext(BaseModel):
    """由应用层提供、在一次运行期间固定的身份、授权和预算。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    caller_id: NonEmptyText  # 由服务端确认的调用者 ID。
    index_version_id: NonEmptyText  # 本次运行固定使用的索引版本。
    allowed_document_version_ids: frozenset[NonEmptyText]  # 允许读取的归档版本 ID，空集合表示无权限。
    max_model_calls: int = Field(strict=True, ge=1)  # 本次运行允许调用模型的总次数上限。
    max_tool_calls: int = Field(strict=True, ge=0)  # 本次运行允许调用工具的总次数上限。
    timeout_seconds: float = Field(strict=True, gt=0, allow_inf_nan=False)  # 整次运行的超时上限，单位为秒。


class RunState(BaseModel):
    """某一时刻的通用执行进度，由运行时随执行更新。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: NonEmptyText  # 用于关联本次运行及其事件的 ID。
    status: RunStatus = "pending"  # 当前执行状态，初始为待运行。
    model_calls: int = Field(default=0, strict=True, ge=0)  # 本次运行已调用模型的次数。
    tool_calls: int = Field(default=0, strict=True, ge=0)  # 本次运行已调用工具的次数。
    search_attempts: int = Field(default=0, strict=True, ge=0)
    repairs: int = Field(default=0, strict=True, ge=0)
    stop_reason: NonEmptyText | None = None  # 运行结束的原因，未结束时为空。

    @model_validator(mode="after")
    def validate_stop_reason(self) -> Self:
        """只有运行结束后才记录结束原因，且结束时必须记录原因。"""
        finished = self.status not in {"pending", "running"}
        if finished != (self.stop_reason is not None):
            raise ValueError("运行结束时必须提供结束原因，未结束时应留空")
        return self
