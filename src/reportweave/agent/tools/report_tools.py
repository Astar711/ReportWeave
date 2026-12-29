"""年报工具的执行逻辑。授权范围、公司名称和检索服务均由服务端提供。"""

from collections.abc import Mapping, Sequence
from typing import Protocol

from reportweave.agent.runtime.guards import RunStopped
from reportweave.agent.tools.contracts import (
    CompanyReports,
    ListReportsResult,
    ReportSearchHit,
    SearchReportInput,
    SearchReportResult,
    ToolError,
)
from reportweave.domain.report_scope import ReportScope, ReportVersionConflict
from reportweave.domain.chunks import Chunk
from reportweave.reliability import DependencyError, PartialSearch

# 按序列化后的字符数计入正文、表头和出处，防止大表挤占模型上下文。
MAX_RESULT_CHARS = 32_000


class SearchService(Protocol):
    """真实检索与测试替身共用的单报告搜索接口。"""

    def __call__(
        self, *, index_version_id: str, document_version_id: str, query: str, limit: int
    ) -> Sequence[Chunk] | PartialSearch: ...


def list_reports(
    scope: ReportScope, *, company_names: Mapping[str, str] | None = None
) -> ListReportsResult:
    """按证券代码汇总可见年度，不查询正文，也不暴露内部版本 ID。"""
    years: dict[str, set[int]] = {}
    for report in scope.reports:
        years.setdefault(report.stock_code, set()).add(report.report_year)

    return ListReportsResult(companies=tuple(
        CompanyReports(
            stock_code=code,
            company_name=company_names.get(code) if company_names else None,
            report_years=tuple(sorted(years[code])),
        )
        for code in sorted(years)
    ))


def _to_hit(chunk: Chunk) -> ReportSearchHit:
    """保留解释命中所需的上下文，避免重复返回整张表的数据单元格。"""
    table = chunk.table
    return ReportSearchHit(
        chunk_id=chunk.chunk_id,
        document_version_id=chunk.document_version_id,
        text=chunk.text,
        section_path=chunk.section_path,
        table_title=table.title if table else None,
        row_evidence=chunk.row_evidence,
        row_parent=chunk.row_parent,
        header_cells=table.header_cells if table else (),
        unit=table.unit if table else None,
        currency=table.currency if table else None,
        sources=chunk.sources,
        usage=chunk.usage,
    )


def fits_search_result(chunks: Sequence[Chunk]) -> bool:
    """供检索组装时注入，按实际工具 JSON 计算长度，工具出口仍执行最终校验。"""
    result = SearchReportResult(hits=tuple(_to_hit(chunk) for chunk in chunks))
    return len(result.model_dump_json()) <= MAX_RESULT_CHARS


def search_report_content(
    params: SearchReportInput, scope: ReportScope, search_service: SearchService
) -> SearchReportResult | ToolError:
    """仅检索唯一授权的年报全文。参数由工具入口按 SearchReportInput 校验。"""
    try:
        version_id = scope.resolve(params.stock_code, params.report_year)
    except ReportVersionConflict:
        return ToolError(code="version_conflict", message="该年度有多个可用全文版本，无法唯一确定。")
    if version_id is None:
        return ToolError(code="forbidden", message="当前范围内没有可查询的对应年报。")

    try:
        chunks = search_service(
            index_version_id=scope.index_version_id,
            document_version_id=version_id,
            query=params.query,
            limit=params.limit,
        )
        missing = ()
        if isinstance(chunks, PartialSearch):
            missing, chunks = chunks.missing, chunks.chunks
            if not chunks:
                return ToolError(code="execution_failed", message="部分检索服务不可用，本次空结果不能证明未披露。")
        # 先检查整批结果，任何越界命中都不能进入模型上下文。
        if len(chunks) > params.limit or any(c.document_version_id != version_id for c in chunks):
            return ToolError(code="execution_failed", message="检索结果未通过范围或数量校验。")
        result = SearchReportResult(hits=tuple(_to_hit(chunk) for chunk in chunks), degraded=missing)
        if len(result.model_dump_json()) > MAX_RESULT_CHARS:
            return ToolError(code="execution_failed", message="检索结果超过单次返回长度上限。")
        return result
    except RunStopped:
        raise
    except TimeoutError:
        return ToolError(code="timeout", message="年报检索超时。")
    except DependencyError:
        return ToolError(code="execution_failed", message="检索通道暂不可用，不能据此推断报告内容。")
    except Exception:
        # 适配层不向模型暴露下游异常中的文件路径或连接信息。
        return ToolError(code="execution_failed", message="年报检索服务未能返回有效结果。")
