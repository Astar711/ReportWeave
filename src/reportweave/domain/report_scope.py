"""当前可读年报的纯领域类型，不访问数据库或归档。"""

from dataclasses import dataclass


class ReportVersionConflict(ValueError):
    """同一公司同一年有多个可用全文版本，不能自动确定查询对象。"""


@dataclass(frozen=True)
class ScopedReport:
    """授权范围内可供工具解析的年报版本。"""

    stock_code: str
    report_year: int
    document_version_id: str


@dataclass(frozen=True)
class ReportScope:
    """供目录和搜索工具共享，仅在当前运行内使用。"""

    index_version_id: str
    reports: tuple[ScopedReport, ...]

    def resolve(self, stock_code: str, report_year: int) -> str | None:
        """返回唯一可查版本。未授权和未收录对调用方表现一致。"""
        matches = [
            report.document_version_id
            for report in self.reports
            if report.stock_code == stock_code and report.report_year == report_year
        ]
        if len(matches) > 1:
            raise ReportVersionConflict("该公司该年度有多个可用全文版本，无法唯一确定")
        return matches[0] if matches else None
