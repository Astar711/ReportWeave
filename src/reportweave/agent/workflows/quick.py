"""仅对可完整匹配的单问使用授权工具，复用正常核验与交付入口。"""

import re
from decimal import Decimal, InvalidOperation

from reportweave.domain.answers import Answer, Citation, Fact

DIRECTORY = re.compile(
    r"请?(?:按公司)?(?:我能查看哪些|可以查看哪些|有哪些|当前有哪些|可查的有哪些|可查看哪些|列出所有)"
    r"(?:可查的?)?年报(?:和年度|及年度)?[？?。]?"
)


def request(task, names):
    """限制到明确目录或单一原报合并指标，防止遗漏复合要求。"""
    if any(x != task.original_question for x in task.semantic_requirements):
        return None
    if task.ambiguities or task.deliverables or task.claims or task.comparisons:
        return None
    q = task.original_question
    if task.operations == {"directory"} and DIRECTORY.fullmatch(q):
        return "list_reports", {}
    if task.answer_mode is not None:
        return None  # 在线数值问答由 Agent 自选检索路径，注册表统一决定交付。
    if task.operations != {"numeric"} or len(task.facts) != 1:
        return None
    f = task.facts[0]
    if f.report_year not in (None, f.year) or f.unit not in (None, "元"):
        return None
    if f.metric not in {"营业收入", "营业总收入", "营业成本", "销售费用", "管理费用"}:
        return None
    for alias in (f.stock_code, (names or {}).get(f.stock_code)):
        if alias and re.fullmatch(
            rf"(?:请问)?{re.escape(alias)}{f.year}年度?(?:合并口径)?的?{f.metric}(?:为多少|是多少|多少)元?[？?。]?", q
        ):
            return "search_report_content", dict(stock_code=f.stock_code, report_year=f.year,
                                                 query="合并利润表 " + f.metric, limit=5)
    return None


def directory_text(listing):
    """只展示本轮完整授权目录。"""
    return "\n".join(
        f"{c.company_name or ''}（{c.stock_code}）：" + "、".join(map(str, c.report_years))
        for c in listing.companies) or "当前没有可查看的年报。"


def candidate(task, *, listing, hits):
    """没有唯一可引用行时保留回执，让 Agent 接手。"""
    if task.operations == {"directory"}:
        if listing is None:
            return None
        return Answer(text=directory_text(listing))
    f = task.facts[0]
    rows = [(h, h.row_evidence) for h in hits.values()
            if h.row_evidence and h.row_evidence.scope == "合并" and h.unit == "元"
            and f.year in h.row_evidence.years and h.row_evidence.label.endswith(f.metric)
            and len(h.text) <= 4096]
    if len(rows) != 1:
        return None
    h, row = rows[0]
    try:
        value = Decimal(row.amounts[row.years.index(f.year)].replace(",", ""))
        ref = Citation(chunk_id=h.chunk_id, document_version_id=h.document_version_id,
                       pdf_page=row.source.pdf_page, quote=h.text)
        fact = Fact(id=f.id, year=f.year, metric=f.metric, unit="元", value=value, citation=ref, basis="合并")
        return Answer(text=f"{f.stock_code} {f.year} 年合并口径{f.metric}为 {value:f}元（PDF 第{ref.pdf_page}页）。",
                      facts=(fact,))
    except (ValueError, InvalidOperation):
        return None
