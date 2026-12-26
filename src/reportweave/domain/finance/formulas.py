"""比率公式 v1，调用方负责核实来源和公司。"""

from decimal import Decimal, localcontext

RATIOS = {
    "gross_margin": ("毛利率", "营业收入", "营业成本"),
    "net_margin": ("净利率", "净利润", "营业收入"),
    "debt_ratio": ("资产负债率", "负债合计", "资产总计"),
}


def ratio(left, right, operation, converted):
    """按左侧单位计算，拒绝混用不同会计口径。"""
    label, first, second = RATIOS[operation]
    if (left.metric, right.metric) != (first, second) or left.year != right.year:
        raise ValueError(f"{label}需要同年{first}及{second}")
    if not left.basis or left.basis != right.basis or left.restated != right.restated:
        raise ValueError("计算口径不明确或不一致")
    with localcontext() as ctx:
        ctx.prec = 50
        a, b = left.value, converted
        if operation == "gross_margin":
            a, b = a - b, a
        if b <= 0:
            raise ValueError("比率分母必须为正")
        return (a * 100 / b).quantize(Decimal("0.01")), "%"
