"""候选回答引用原始年报，表格和图表只引用事实 ID。"""

import re
from decimal import Decimal
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator

from reportweave.domain.requirements import Contract, GoalRevision, Text, Unit


class Citation(Contract):
    """定位一段年报原文，供核验器与实际检索结果比对。"""

    # 文档版本与块 ID 共同定位证据，避免不同年报的同名块混淆。
    document_version_id: Text
    chunk_id: Text
    pdf_page: int = Field(strict=True, ge=1)  # PDF 页码从 1 开始。
    quote: Text  # 原文摘录，供核验器检查数值和口径。


class TextFact(Contract):
    """关联原文的文本事实。"""

    id: Text
    value: Text
    citation: Citation


class Fact(Contract):
    """一项带有出处的财务数值，供核验、计算和展示复用。"""

    id: Text  # 回答某项明确要求时，沿用对应 FactRequirement 的 ID。
    metric: Text
    year: int = Field(strict=True, ge=1000, le=9999)  # 数值所属财年，可与报告年度不同。
    # 用十进制表示金额，最多 26 位有效数字，其中小数最多 8 位。
    value: Decimal = Field(max_digits=26, decimal_places=8)
    unit: Unit
    citation: Citation  # 每项数值都必须单独关联出处。
    basis: Literal["合并", "母公司"] | None = None
    restated: bool | None = None  # None 表示未知，False 表示明确未重述。


    @field_validator("value", mode="before")
    @classmethod
    def grouped_decimal(cls, value):
        """仅去除合法的三位分组，保留小数精度，拒绝错位分隔符。"""
        if isinstance(value, str) and re.fullmatch(r"[+-]?\d{1,3}([,，])\d{3}(?:\1\d{3})*(?:\.\d+)?", value):
            return value.replace(",", "").replace("，", "")
        return value


class ChartSpec(Contract):
    """描述图型及数据顺序，具体 ECharts 配置由应用层生成。"""

    kind: Literal["line", "bar"]
    # 只引用 facts 中的 ID，避免模型为图表再生成一份数值。
    fact_ids: tuple[Text, ...] = Field(min_length=2, max_length=100)


class ReviewRequest(Contract):
    """模型只选择本轮命中的定位块，页码和原文由应用层回填。"""

    fact_id: Text
    document_version_id: Text
    chunk_id: Text


class Answer(Contract):
    """模型提交的候选回答。普通对话只需正文，其他字段按任务填写。"""

    text: Text
    text_facts: tuple[TextFact, ...] = ()
    facts: tuple[Fact, ...] = Field(default=(), max_length=100)
    pending_review: tuple[ReviewRequest, ...] = Field(default=(), max_length=8)
    citations: tuple[Citation, ...] = ()  # 补充正文引用，例如经营风险的原文依据。
    table: tuple[Text, ...] = Field(default=(), max_length=100,
                                   description='按展示顺序仅填 facts 的 id，如 ["f1","f2"]，禁止表头、行文本或金额。')
    chart: ChartSpec | None = None
    unavailable: frozenset[Text] = frozenset()  # 暂时无法取得的事实 ID，缺失不等于零。
    limitations: tuple[Text, ...] = ()  # 向用户说明缺项或可比性限制。
    # 记录本次候选提出的探索目标调整，由评审流程合并到任务中。
    revisions: tuple[GoalRevision, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def check_references(self) -> Self:
        """检查回答内部的引用关系。原文是否支持结论由业务核验器检查。"""
        ids = {f.id for f in self.facts}
        texts = {f.id for f in self.text_facts}
        if len(texts) != len(self.text_facts) or texts & (ids | self.unavailable | self.pending_ids):
            raise ValueError("文本事实 ID 冲突")
        pending = self.pending_ids
        if len(pending) != len(self.pending_review) or pending & (ids | self.unavailable):
            raise ValueError("待核验项重复或与已核验、缺失事实冲突")
        # & 取交集。同一项不能既给出数值又声明缺失。
        if self.unavailable and (not self.limitations or self.unavailable & ids):
            raise ValueError("缺失事实必须单列并说明局限")
        if len(ids) != len(self.facts):
            raise ValueError("事实 ID 重复")
        # 表格和图表分别检查。各自内部不能重复引用，也不能指向不存在的事实。
        for field, keys in (("table", self.table), ("chart.fact_ids", self.chart.fact_ids if self.chart else ())):
            if len(set(keys)) != len(keys) or not set(keys) <= ids:
                raise ValueError(f"{field} 只允许引用已有且不重复的事实 ID")
        return self

    @property
    def pending_ids(self) -> frozenset[str]:
        return frozenset(item.fact_id for item in self.pending_review)
