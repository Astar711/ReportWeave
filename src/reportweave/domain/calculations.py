"""由应用程序生成的单轮计算与图表来源。"""

from decimal import Decimal
from typing import Literal

from .requirements import Contract, Text


class Calculation(Contract):
    """操作数有序，第二项是基期。换算后两个金额使用左侧单位。"""

    id: Text
    operation: Literal["growth", "difference", "gross_margin", "net_margin", "debt_ratio"]
    operand_fact_ids: tuple[Text, Text]
    formula_version: Literal["v1"] = "v1"
    base_value: Decimal
    result: Decimal
    unit: Text
    comparative_row: Text | None = None  # 所属原页由较新财年的事实引用定位。


class PointSource(Contract):
    """定位到同一轮的事实或计算，避免按数值匹配重复点。"""

    kind: Literal["fact", "calculation"]
    id: Text
