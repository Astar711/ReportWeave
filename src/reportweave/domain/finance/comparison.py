"""只对请求比较的事实判断可比性，不自行推断口径。"""

from decimal import Decimal, localcontext

from reportweave.domain.answers import Fact

from reportweave.domain.finance.formulas import RATIOS, ratio

SCALES = {"千元": 1000, "元": 1, "万元": 10000, "亿元": 100000000}


def converted_base(left: Fact, right: Fact) -> Decimal:
    """按左操作数单位换算基期，展示公式与实际计算共用规则。"""
    if left.unit == right.unit:
        return right.value
    if left.unit not in SCALES or right.unit not in SCALES:
        raise ValueError("单位不可换算")
    with localcontext() as ctx:
        ctx.prec = 50
        return right.value * SCALES[right.unit] / SCALES[left.unit]


class UnconfirmedBasis(ValueError):
    """缺少跨期可比性证据时，保留核验过的原值。"""


def compare(left: Fact, right: Fact, operation: str, *, verified_columns: bool = False) -> tuple[Decimal, str]:
    """先校验口径，再以十进制执行差额或增长率计算。"""
    if operation in RATIOS:
        return ratio(left, right, operation, converted_base(left, right))
    if left.metric != right.metric:
        raise ValueError("指标不一致")
    if left.year != right.year or (left.restated != right.restated):
        if left.basis is None or left.basis != right.basis:
            raise ValueError("跨期报表口径不明确或不一致")
        # 同一张报表明列的两期数字可以按披露口径比较，仍保持重述状态未知。
        if left.restated is None and right.restated is None and not verified_columns:
            raise UnconfirmedBasis("跨期重述口径未知，未能从同一报表行确认两期可比金额")
        if left.restated != right.restated:
            raise ValueError("跨期重述口径不明确或不一致")
    elif left.basis != right.basis:
        raise ValueError("报表口径不一致")
    with localcontext() as ctx:
        ctx.prec = 50
        other = converted_base(left, right)
        if operation == "growth":
            if other <= 0 or left.year <= right.year:
                raise ValueError("增长率需要正基数及明确的前后期")
            return ((left.value - other) * 100 / other).quantize(Decimal("0.01")), "%"
        if operation not in ("compare", "difference"):
            raise ValueError("不支持的运算")
        return left.value - other, left.unit
