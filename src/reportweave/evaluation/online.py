"""固定六份年报的正文定位小样本，检查可引用性、数值片段与 PDF 页码。"""

from dataclasses import replace
from time import monotonic

from reportweave.agent.tools.contracts import SearchReportInput, ToolError
from reportweave.agent.tools.report_tools import search_report_content

# 原 PDF 人工可核对的目标页。营业总收入与营业收入分别标注，不能互换。
CASES = (
    ("000858", 2023, "经营计划实际完成情况 营业总收入", 22, "832.72"),
    ("000858", 2024, "经营计划实际完成情况 营业总收入", 21, "891.75"),
    ("000858", 2025, "经营计划实际完成情况 营业总收入", 21, "405.29"),
    ("600519", 2023, "审计报告 营业收入的确认 营业收入发生额", 56, "14,769,360.50"),
    ("600519", 2024, "审计报告 贵州茅台公司的营业收入为人民币多少万元", 56, "17,089,915.23"),
    ("600519", 2025, "审计报告 贵州茅台公司的营业收入为人民币多少万元", 54, "16,883,810.25"),
)


def audit_search(search, scope):
    """同题对照，计时含查询、原块回取及组装，不含模型初始化。"""
    for code, year, query, page, value in CASES:
        params = SearchReportInput(stock_code=code, report_year=year, query=f"{year}年{query}", limit=5)
        for mode, service in (("rrf", replace(search, reranker=None)), ("rerank", search)):
            start = monotonic()
            result = search_report_content(params, scope, service)
            if isinstance(result, ToolError):
                raise RuntimeError(f"{code}/{year} 检索失败 {result.code}")
            rank = next((i for i, h in enumerate(result.hits, 1) if h.usage == "evidence"
                         and value in h.text and page in {s.pdf_page for s in h.sources}), None)
            yield dict(code=code, year=year, mode=mode, expected_page=page, rank=rank,
                       elapsed_ms=round((monotonic() - start) * 1000, 1),
                       chunk_ids=[h.chunk_id for h in result.hits])


# 人工核对合并利润表的营业收入行。单位元，与营业总收入不能通用。
ROW_CASES = (
    ("000858", 2023, 57, "83,272,067,317.19"),
    ("000858", 2024, 60, "89,175,178,322.70"),
    ("000858", 2025, 56, "40,528,509,770.23"),
    ("600519", 2023, 63, "147,693,604,994.14"),
    ("600519", 2024, 63, "170,899,152,276.34"),
    ("600519", 2025, 61, "168,838,102,514.79"),
)


def audit_rows(search, scope):
    """只有原页、年度、金额、科目及口径通过应用层核验才算命中。"""
    from reportweave.application.verification.evidence import check_evidence
    from reportweave.domain.answers import Answer, Citation, Fact

    for code, year, page, value in ROW_CASES:
        request = SearchReportInput(stock_code=code, report_year=year, query=f"合并利润表 {year}年度 营业收入", limit=5)
        result = search_report_content(request, scope, search)
        if isinstance(result, ToolError):
            raise RuntimeError(result.code)
        rank = None
        for index, hit in enumerate(result.hits, 1):
            if not hit.row_evidence:
                continue
            ref = Citation(document_version_id=hit.document_version_id, chunk_id=hit.chunk_id,
                           pdf_page=page, quote=hit.text.splitlines()[-1])
            fact = Fact(id="f1", metric="营业收入", year=year, unit="元", value=value.replace(",", ""),
                        basis="合并", citation=ref)
            if not check_evidence(Answer(text="定位", facts=(fact,)),
                                  {(hit.document_version_id, hit.chunk_id): hit}, scope):
                rank = index
                break
        yield dict(code=code, year=year, expected_page=page, rank=rank)
