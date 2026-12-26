"""单项金额的展示约束。保留事实原值，只在最后输出时舍入一次。"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

from reportweave.domain.answers import Fact
from reportweave.domain.finance.comparison import SCALES
from reportweave.domain.requirements import TaskRequirements

_UNIT = re.compile(r"亿元|万元|千元|元")
_PRECISION = re.compile(r"(?:保留到?|精确到)?(?:小数点后)?([0-8零一二两三四五六七八])位(?:小数)?")
_DIGITS = dict(zip("零一二三四五六七八", range(9)), 两=2)


@dataclass(frozen=True)
class MoneyDisplay:
    """源事实的货币单位与用户要求的展示单位分别存放。"""
    unit: str
    places: int | None

    def amount(self, fact: Fact) -> str:
        """先以精确十进制换算，按指定小数位四舍五入，保留尾零。"""
        if fact.unit not in SCALES:
            raise ValueError("缺少可换算的人民币金额")
        with localcontext() as ctx:
            ctx.prec = 50
            value = fact.value * SCALES[fact.unit] / SCALES[self.unit]
            if self.places is None:
                number = format(value.normalize(), "f")
            else:
                rounded = value.quantize(Decimal(1).scaleb(-self.places), rounding=ROUND_HALF_UP)
                number = format(rounded if rounded else abs(rounded), "f")
        return number + self.unit


def money_display(task: TaskRequirements) -> MoneyDisplay | None:
    """仅接管原问明示的单值展示。其他计算、语义要求及不支持的精度继续走原核验。"""
    if (len(task.facts) != 1 or task.facts[0].kind != "numeric" or task.claims or task.comparisons
            or task.deliverables or task.ambiguities or task.revisions or task.semantic_requirements
            or not task.operations <= {"numeric", "calculate"}):
        return None
    q = re.sub(r"\s+", "", task.original_question)
    if (not re.search(r"换算|折算|换成|转成|转换|以.{1,4}为单位|(?:用|按).{1,4}(?:展示|表示|列示|显示|报)|保留|精确到", q)
            or re.search(r"不(?!变)|别|截断|舍去|取整|向上|向下|进一|有效数字|百分|比例|增长|差额|同比|环比|"
                         r"每股|汇率|美元|港元|日元|欧元|原文|原因|分析|解释|是否|对吗|核对|计算过程|公式", q)):
        return None
    # “从元换算成亿元”中前者指来源，金额断言或多种展示单位不作单值处理。
    q = re.sub(r"(?:从|由)(?:人民币)?(?:亿元|万元|千元|元)(?=换算|折算|转)", "", q)
    units = _UNIT.findall(q)
    if len(units) != 1 or re.search(r"\d(?:亿元|万元|千元|元)|元素", q):
        return None
    matches = list(_PRECISION.finditer(q))
    if not matches:
        return None if re.search(r"小数|保留|精确到|四舍五入", q) else MoneyDisplay(units[0], None)
    if len(matches) != 1:
        return None
    match = matches[0]
    if (match.start() and q[match.start()-1] in "0123456789十百") or "位数" in q:
        return None
    digit = match[1]
    return MoneyDisplay(units[0], int(digit) if digit.isdecimal() else _DIGITS[digit])
