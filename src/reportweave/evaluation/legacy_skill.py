"""只用于校验历史快照中的工具参数，不提供执行入口。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SkillInput(BaseModel):
    """数值只能指向本次搜索中的已授权行。"""

    model_config = ConfigDict(extra="forbid")
    skill: Literal["financial-calculation", "financial-comparability"]
    action: Literal["load", "reference", "run"]
    reference: Literal["rules", "examples"] | None = None
    operation: Literal["difference", "growth", "gross_margin", "net_margin", "debt_ratio"] | None = None
    left_fact: str | None = None
    right_fact: str | None = None
    left_chunk: str | None = Field(default=None, max_length=256)
    right_chunk: str | None = Field(default=None, max_length=256)
    left_year: int | None = None
    right_year: int | None = None
