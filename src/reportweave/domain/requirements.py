"""用户要求是只读基线，探索子目标独立演进。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

# 复用文本校验规则，去掉首尾空白后仍须有内容。
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]


class Contract(BaseModel):
    """领域契约的公共基类，统一限制字段修改、额外输入和非有限数值。"""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class FactRequirement(Contract):
    """用户希望查到的一项事实，将公司、财年和指标绑定在一起。"""

    id: Text  # 本次任务内的标识，例如 f1，供比较项引用。
    stock_code: str = Field(pattern=r"^[0-9]{6}$")
    # 例如查 2025 年年报披露的 2024 年营收，year 为 2024，report_year 为 2025。
    year: int = Field(ge=1000, le=9999, strict=True)
    report_year: int | None = Field(default=None, ge=1000, le=9999, strict=True)
    metric: Text
    unit: Text | None = None  # 未指定单位时留空，避免额外限制回答。
    source: Text  # 原话或已授权历史中的片段


class ComparisonRequirement(Contract):
    """通过事实 ID 指定比较对象，左右顺序决定差额和增长率的计算方向。"""

    left: Text
    right: Text  # 计算增长率时作为基期。
    operation: Literal["compare", "difference", "growth"] = "compare"


class GoalRevision(Contract):
    """记录 Agent 增加或放弃某个探索目标的理由，只作用于探索目标。"""

    goal: Text
    action: Literal["add", "drop"]
    reason: Text


class TaskRequirements(Contract):
    """汇总一轮提问的验收要求、待澄清信息与 Agent 的探索记录。"""

    original_question: Text  # 保留原问，评审时可检查结构化提取是否遗漏要求。
    facts: tuple[FactRequirement, ...] = ()
    comparisons: tuple[ComparisonRequirement, ...] = ()
    deliverables: frozenset[Literal["table", "chart"]] = frozenset()
    chart_type: Literal["line", "bar"] | None = None
    semantic_requirements: tuple[Text, ...] = ()  # 保留“分析原因”等开放式要求。
    ambiguities: tuple[Text, ...] = ()  # 例如“上一年”缺少参照年份。
    revisions: tuple[GoalRevision, ...] = ()  # 按发生顺序保存，供 active_goals 回放。

    @model_validator(mode="after")
    def check_links(self) -> Self:
        """各字段校验通过后，再检查事实、比较和图表要求之间的关系。"""
        # 集合自动去重，数量减少说明多个事实共用了同一个 ID。
        ids = {fact.id for fact in self.facts}
        if len(ids) != len(self.facts):
            raise ValueError("事实 ID 重复")
        for pair in self.comparisons:
            # 集合的 <= 表示子集，左右两项都必须引用已声明的事实。
            if pair.left == pair.right or not {pair.left, pair.right} <= ids:
                raise ValueError("比较必须绑定两个不同的已声明事实")
        # 用户可以要求画图而不指定图型，此时交给 Agent 选图。
        if self.chart_type and "chart" not in self.deliverables:
            raise ValueError("指定图型需要图表交付要求")
        return self

    @property
    def active_goals(self) -> frozenset[str]:
        """按顺序回放修订，得到当前仍有效的探索目标。"""
        goals = set()
        for revision in self.revisions:
            if revision.action == "add":
                goals.add(revision.goal)
            else:
                goals.discard(revision.goal)  # 目标已不存在时，重复放弃也不会报错。
        return frozenset(goals)  # 返回只读结果，避免维护第二份可变状态。
