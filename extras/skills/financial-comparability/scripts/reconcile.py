"""Reconcile two disclosures of the same fiscal fact. No network or file access."""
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


def run(data):
    """Report discrepancies without inferring a reason or picking the correct version."""
    left, right = data["left"], data["right"]
    with localcontext() as ctx:
        ctx.prec = 80
        x, y = amount(left), amount(right)
        conflicts = [k for k in ("company", "metric", "year", "basis") if left[k] != right[k]]
        status = "incompatible" if conflicts else "same_value" if x == y else "different_value"
        return dict(status=status, conflicts=conflicts, left_yuan=format(x, "f"), right_yuan=format(y, "f"),
                    delta_yuan=None if conflicts else format(y - x, "f"),
                    sources=[left["source"], right["source"]])

if __name__ == "__main__":
    try:
        data = json.loads(sys.stdin.buffer.read(65536), parse_float=Decimal)
        print(json.dumps(run(data), ensure_ascii=True))
    except (KeyError, ValueError, ArithmeticError, TypeError, AttributeError) as error:
        print(json.dumps({"error": str(error)}))
        sys.exit(2)
