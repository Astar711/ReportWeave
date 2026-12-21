from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from reportweave.agent.tools.contracts import SearchReportInput, ToolError
from reportweave.agent.tools.report_tools import MAX_RESULT_CHARS, list_reports, search_report_content
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.chunks import Chunk

REPORT = ScopedReport("000858", 2024, "a")
SCOPE = ReportScope("idx", (REPORT, ScopedReport("600519", 2024, "b")))
PARAMS = SearchReportInput(query="营收", stock_code="000858", report_year=2024)
PAGE = {"pdf_page": 12}


def chunk(version="a", text="营业收入"):
    return Chunk(chunk_id="c", document_version_id=version, kind="text", text=text,
                 sources=[PAGE], usage="reference_only")


def test_list_reports_groups_only_visible_companies():
    scope = ReportScope("idx", (*SCOPE.reports, ScopedReport("000858", 2023, "c"), REPORT))
    result = list_reports(scope, company_names={"000858": "五粮液", "999999": "不可见"})
    assert [(c.stock_code, c.company_name, c.report_years) for c in result.companies] == [
        ("000858", "五粮液", (2023, 2024)), ("600519", None, (2024,)),
    ]
    assert list_reports(ReportScope("idx", ())).companies == ()


@pytest.mark.parametrize("reports,code", [
    ((), "forbidden"),
    ((REPORT, ScopedReport("000858", 2024, "other")), "version_conflict"),
])
def test_reject_before_search(reports, code):
    service = Mock()
    result = search_report_content(PARAMS, ReportScope("idx", reports), service)
    assert result.code == code
    service.assert_not_called()


def test_empty_search_and_exact_service_arguments():
    service = Mock(return_value=[])
    assert search_report_content(PARAMS, SCOPE, service).hits == ()
    service.assert_called_once_with(index_version_id="idx", document_version_id="a", query="营收", limit=5)


def test_table_and_reference_context():
    header = dict(row_index=0, column_index=0, text="本年", source=PAGE, is_header=True)
    cell = dict(row_index=1, column_index=0, text="100", source=PAGE)
    table = Chunk(
        chunk_id="t", document_version_id="a", kind="table", text="营收 100",
        section_path=["财务报表"], sources=[PAGE], usage="evidence",
        table=dict(title="利润表", unit="元", currency="人民币", header_cells=[header], cells=[cell]),
    )
    result = search_report_content(PARAMS, SCOPE, Mock(return_value=[table, chunk()]))
    hit, reference = result.hits
    assert (hit.table_title, hit.unit, hit.currency) == ("利润表", "元", "人民币")
    assert hit.header_cells == table.table.header_cells
    assert hit.section_path == table.section_path and hit.sources == table.sources
    assert hit.usage == "evidence" and reference.usage == "reference_only"


@pytest.mark.parametrize("chunks", [
    [chunk(), chunk("b")], [chunk()] * 6, [chunk(text="字" * MAX_RESULT_CHARS)],
])
def test_reject_out_of_scope_or_oversized_response(chunks):
    result = search_report_content(PARAMS, SCOPE, Mock(return_value=chunks))
    assert isinstance(result, ToolError) and result.code == "execution_failed"


@pytest.mark.parametrize("error,code", [
    (TimeoutError("secret"), "timeout"), (RuntimeError("secret"), "execution_failed"),
])
def test_safe_errors(error, code):
    result = search_report_content(PARAMS, SCOPE, Mock(side_effect=error))
    assert result.code == code and "secret" not in result.message


def test_query_size_limit():
    with pytest.raises(ValidationError):
        SearchReportInput(query="字" * 513, stock_code="000858", report_year=2024)
