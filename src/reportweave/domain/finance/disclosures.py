"""披露选择只约束取数来源。金额不同、报告更晚均不能证明发生过重述。"""
import re
from decimal import Decimal

from reportweave.domain.requirements import FactRequirement


def bind_disclosure(req: FactRequirement, question: str, *, single: bool):
    """保留明确的来源年报。多目标按各自原话处理，避免修饰词串到相邻事实。"""
    if req.kind != "numeric":
        return req
    source = question if single else (req.source if req.source in question and req.source != question else "")
    source = "".join(source.split())
    mode = req.disclosure
    if re.search(r"最初发布|首发版|首次披露版|更正公告[前后]|更正[前后]的?版本|截至.+最新", source):
        mode = "edition"
    elif re.search(r"(?:调整|重述)前", source):
        mode = "before"
    elif re.search(r"重述后|重述(?:金额|数|值|口径|版)|按重述|经(?:追溯)?重述", source):
        mode = "restated"
    elif re.search(r"调整后|按调整口径|经追溯调整", source):
        mode = "adjusted"
    elif not mode and re.search(r"原报(?!告)|原年报", source):
        mode = "annual"
    elif not mode and re.search(r"下一年报|次年年报|后报比较列|次年比较列", source):
        mode = "comparative"
    if not mode:
        return req
    year = req.report_year
    if year is None and mode == "annual":
        year = req.year
    elif year is None and mode == "comparative":
        year = req.year + 1 if req.year < 9999 else None
    return req.model_copy(update={"report_year": year, "disclosure": mode})


def disclosure_pair(a, b, left, right, operation):
    """复用 difference 公式和两条计算血缘，额外校验同一财年两次披露的业务维度。"""
    specified = {a.disclosure, b.disclosure} == {"annual", "comparative"}
    if (a.stock_code, a.year, a.metric) != (b.stock_code, b.year, b.metric):
        if specified:
            raise ValueError("原报与后报必须核对同公司、同财年、同科目的一项披露")
        return None
    if left.citation.document_version_id == right.citation.document_version_id:
        if specified or a.report_year != b.report_year and a.report_year and b.report_year:
            raise ValueError("两次披露不能使用同一文档版本")
        return None
    years = a.report_year, b.report_year
    if (operation not in ("difference", "compare") or None in years or min(years) != a.year
            or max(years) <= a.year or left.year != right.year or left.year != a.year
            or not left.basis or left.basis != right.basis or a.basis not in (None, left.basis)
            or b.basis not in (None, right.basis) or left.metric != right.metric):
        raise ValueError("披露核对需同一财年、同一科目和口径，明确原报和后报，不能计算经营增长率")
    return years


def adjustment_match(text, fact, mode):
    """严格核对单句明示的期间、口径、科目、调整方向和结果。政策段落本身不足以认定单项金额。"""
    if mode not in ("restated", "adjusted", "before") or not fact.basis:
        return False
    term = {"restated": r"(?:前期差错更正)?(?:追溯)?重述后",
            "adjusted": r"(?:会计政策变更)?(?:追溯)?调整后",
            "before": r"(?:追溯)?(?:调整|重述)前"}[mode]
    key = rf"{fact.year}年(?:度)?{fact.basis}(?:口径)?{re.escape(fact.metric)}"
    number = r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    pattern = rf"(?:{key}(?:经)?{term}|{term}(?:的)?{key})(?:金额)?(?:为|[：:]){number}{re.escape(fact.unit)}"
    values = []
    for line in re.split(r"[。！？；\n]", text):
        matched = re.fullmatch(pattern, "".join(line.split()))
        if matched:
            values.append(Decimal(matched[1].replace(",", "")))
    return bool(values) and set(values) == {fact.value}
