"""Compute supported financial measures from two attributed facts, using Python 3.9+."""
import json
import sys
from decimal import Decimal, localcontext

SCALE = {"元": 1, "千元": 1000, "万元": 10000, "亿元": 100000000}


def amount(row):
    """Validate an attributed, exact decimal and convert it to yuan."""
    for key in ("company", "metric", "basis", "source"):
        if not isinstance(row[key], str) or not row[key].strip():
            raise ValueError("missing " + key)
    if row["basis"] not in ("合并", "母公司") or row["currency"] != "CNY":
        raise ValueError("unsupported currency or basis")
    if type(row["year"]) is not int or not 1900 <= row["year"] <= 2200:
        raise ValueError("invalid fiscal year")
    import re
    if not re.fullmatch(r"-?[0-9]{1,26}(?:[.][0-9]{1,8})?", str(row["value"])):
        raise ValueError("expected decimal string without separators")
    return Decimal(str(row["value"])) * SCALE[row["unit"]]


PAIRS = {"gross_margin": ("营业收入", "营业成本"), "net_margin": ("净利润", "营业收入"),
         "debt_ratio": ("负债合计", "资产总计")}


def run(data):
    """Keep the two source references and reject ambiguous comparisons."""
    left, right, op = data["left"], data["right"], data["operation"]
    with localcontext() as ctx:
        ctx.prec = 80
        x, y = amount(left), amount(right)
        if left["basis"] != right["basis"]:
            raise ValueError("basis mismatch")
        if op != "difference" and left["company"] != right["company"]:
            raise ValueError("company mismatch")
        if op in PAIRS:
            if (left["metric"], right["metric"]) != PAIRS[op] or left["year"] != right["year"]:
                raise ValueError("incorrect operands")
        elif op in ("difference", "growth"):
            if left["metric"] != right["metric"]:
                raise ValueError("metric mismatch")
            if left["year"] != right["year"] and (not left.get("statement") or
                    left["statement"] != right.get("statement") or left["company"] != right["company"]):
                raise ValueError("require comparable columns of one statement")
            if op == "growth" and left["year"] <= right["year"]:
                raise ValueError("expected current period first")
        else:
            raise ValueError("unknown operation")
        if op == "difference":
            result, unit = x - y, "元"
        else:
            if op == "gross_margin":
                x, y = x - y, x
            elif op == "growth":
                x -= y
            if y <= 0:
                raise ValueError("non-positive denominator")
            result, unit = (100 * x / y).quantize(Decimal("0.01")), "%"
        return dict(operation=op, version="v1", result=format(result, "f"), unit=unit,
                    sources=[left["source"], right["source"]])

if __name__ == "__main__":
    try:
        data = json.loads(sys.stdin.buffer.read(65536), parse_float=Decimal)
        print(json.dumps(run(data), ensure_ascii=True))
    except (KeyError, ValueError, ArithmeticError, TypeError, AttributeError) as error:
        print(json.dumps({"error": str(error)}))
        sys.exit(2)
