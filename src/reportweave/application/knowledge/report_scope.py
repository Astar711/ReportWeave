"""按本次运行的授权和索引清单生成只读年报目录。"""

from reportweave.agent.runtime.state import RunContext
from reportweave.domain.documents import ReportType
from reportweave.domain.indexes import IndexManifest
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.infrastructure.document_store import DocumentStore


def build_report_scope(context: RunContext, manifest: IndexManifest, store: DocumentStore) -> ReportScope:
    """只读取同时属于当前索引和用户授权范围的登记记录。"""
    if manifest.index_version_id != context.index_version_id:
        raise ValueError("索引清单与运行上下文的版本不一致")

    indexed = {item.document_version_id for item in manifest.inputs if item.chunk_count > 0}
    reports = []
    for version_id in sorted(indexed & context.allowed_document_version_ids):
        version = store.get_version(version_id)
        if version is None or version.version_id != version_id:
            raise ValueError("索引清单与归档登记记录不一致")
        identity = version.identity
        if identity.report_type == ReportType.ANNUAL_REPORT_FULL:
            reports.append(ScopedReport(identity.stock_code, identity.report_year, version_id))

    return ReportScope(context.index_version_id, tuple(reports))
