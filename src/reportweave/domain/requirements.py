"""用户要求是只读基线，探索子目标独立演进。"""

import re
from datetime import date
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, field_serializer, model_validator

# 复用文本校验规则，去掉首尾空白后仍须有内容。
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]


def normalize_unit(unit: str) -> str:
    """仅统一人民币单位的书写形式，不更改币种或倍率。"""
    match = re.fullmatch(r"(?:人民币|CNY)\s*(亿元|万元|千元|元)", unit, re.I)
    return match[1] if match else unit


Unit = Annotated[Text, AfterValidator(normalize_unit)]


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
    # 来源列与调整性质独立。只有用户明确指定时才填写，不能据此宣告已重述。
    disclosure: Literal["annual", "comparative", "adjusted", "restated", "before", "edition"] | None = None
    metric: Text
    parent: Text | None = None  # 原问明确限定的上级科目，金额和角色始终回原表核对。
    as_of: date | None = None  # 明确要求的余额时点。年度发生额不填写。
    basis: Literal["合并", "母公司"] | None = None
    unit: Unit | None = None  # 未指定单位时留空，避免额外限制回答。
    kind: Literal["numeric", "text"] = "numeric"
    source: Text  # 原话或已授权历史中的片段


class ComparisonRequirement(Contract):
    """通过事实 ID 指定比较对象，左右顺序决定差额和增长率的计算方向。"""

    left: Text
    right: Text  # 计算增长率时作为基期。
    operation: Literal["compare", "difference", "growth", "gross_margin", "net_margin", "debt_ratio"] = "compare"


class GoalRevision(Contract):
    """记录 Agent 增加或放弃某个探索目标的理由，只作用于探索目标。"""

    goal: Text
    action: Literal["add", "drop"]
    reason: Text


class Claim(Contract):
    """绑定用户主张与操作数。"""

    fact_id: Text
    source: Text


class TaskRequirements(Contract):
    """汇总一轮提问的验收要求、待澄清信息与 Agent 的探索记录。"""

    memory_target: int = Field(default=0, ge=0, exclude=True)
    memory_edit: bool = Field(default=False, exclude=True, strict=True)
    answer_mode: Literal["structured", "open"] | None = None
    operations: frozenset[Literal["directory", "text", "numeric", "verify", "calculate", "analyze"]] = frozenset()
    claims: tuple[Claim, ...] = ()
    original_question: Text  # 保留原问，评审时可检查结构化提取是否遗漏要求。
    facts: tuple[FactRequirement, ...] = ()
    comparisons: tuple[ComparisonRequirement, ...] = ()
    deliverables: frozenset[Literal["table", "chart"]] = frozenset()
    chart_type: Literal["line", "bar"] | None = None
    semantic_requirements: tuple[Text, ...] = ()  # 保留“分析原因”等开放式要求。
    ambiguities: tuple[Text, ...] = ()  # 例如“上一年”缺少参照年份。
    revisions: tuple[GoalRevision, ...] = ()  # 按发生顺序保存，供 active_goals 回放。

    @field_serializer("operations", "deliverables", when_used="json")
    def ordered(self, values):
        """跨进程恢复时保持集合的 JSON 顺序稳定。"""
        return sorted(values)

    @model_validator(mode="after")
    def check_links(self) -> Self:
        """各字段校验通过后，再检查事实、比较和图表要求之间的关系。"""
        # 集合自动去重，数量减少说明多个事实共用了同一个 ID。
        ids = {fact.id for fact in self.facts}
        if len(ids) != len(self.facts):
            raise ValueError("事实 ID 重复")
        numeric = {f.id for f in self.facts if f.kind == "numeric"}
        if any(c.fact_id not in numeric or c.source not in self.original_question for c in self.claims):
            raise ValueError("主张必须引用原问和数值事实")
        for pair in self.comparisons:
            # 集合的 <= 表示子集，左右两项都必须引用已声明的事实。
            if pair.left == pair.right or not {pair.left, pair.right} <= numeric:
                raise ValueError("比较必须绑定两个不同的已声明事实")
        # 用户可以要求画图而不指定图型，此时交给 Agent 选图。
        if self.chart_type and "chart" not in self.deliverables:
            raise ValueError("指定图型需要图表交付要求")
        return self

    @property
    def source_years(self) -> dict[str, int]:
        """同指标跨期比较优先共用本期报告，显式的来源年度始终保留。"""
        years = {r.id: r.report_year or r.year for r in self.facts}
        by_id = {r.id: r for r in self.facts}
        for pair in self.comparisons:
            a, b = by_id[pair.left], by_id[pair.right]
            if a.stock_code == b.stock_code and a.metric == b.metric and a.year != b.year:
                now, prior = sorted((a, b), key=lambda r: -r.year)
                if prior.report_year is None:
                    years[prior.id] = now.report_year or now.year
        return years

    @property
    def execution_operations(self):
        """以实际交付对象生成执行标签。引用属于证据，只有独立文本目标才需要文本生成。"""
        kinds = set(self.operations)
        if self.facts and self.answer_mode == "structured" and not self.semantic_requirements:
            kinds.difference_update({"numeric", "text"})
        kinds.update(f.kind for f in self.facts)
        if self.claims:
            kinds.add("verify")
        if self.comparisons:
            kinds.add("calculate")
        return frozenset(kinds)

    @property
    def can_render(self) -> bool:
        """注册表、判断和答案生成共用的可渲染性判定。旧契约只允许在核验中使用。"""
        ops = self.execution_operations
        return bool(self.answer_mode != "open" and self.facts
                    and not (self.ambiguities or self.semantic_requirements or self.revisions)
                    and ops <= {"numeric", "verify", "calculate"}
                    and all(r.kind == "numeric" for r in self.facts)
                    and ("verify" not in ops or self.claims)
                    and ("calculate" not in ops or self.comparisons)
                    and all(p.operation != "compare" for p in self.comparisons)
                    and (not self.claims or (len(self.claims) == len(self.facts) == 1
                                            and not self.comparisons and not self.deliverables)))

    @property
    def structured(self) -> bool:
        """只有明确允许结构化交付的任务可以提前结束探索。"""
        return self.answer_mode == "structured" and self.can_render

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
