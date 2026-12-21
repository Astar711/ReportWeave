import pytest
from pydantic import ValidationError

from reportweave.agent.tools.contracts import (
    CompanyReports, ListReportsInput, ListReportsResult, SearchReportInput, ToolError,
)


def test_directory_accepts_no_model_parameters():
    assert ListReportsInput().model_dump() == {}
    with pytest.raises(ValidationError):
        ListReportsInput.model_validate({"caller_id": "other"})


def test_directory_round_trip():
    assert ListReportsResult(companies=[]).companies == ()
    company = CompanyReports(stock_code="000858", report_years=[2024, 2025])
    result = ListReportsResult(companies=[company])
    assert ListReportsResult.model_validate_json(result.model_dump_json()) == result
    assert company.company_name is None


@pytest.mark.parametrize("code, year", [("858", 2024), ("000858", "2024"), ("000858", 999)])
def test_shared_field_constraints(code, year):
    with pytest.raises(ValidationError):
        CompanyReports(stock_code=code, report_years=[year])
    with pytest.raises(ValidationError):
        SearchReportInput(query="营收", stock_code=code, report_year=year)


def test_shared_error():
    error = ToolError(code="execution_failed", message="工具执行失败")
    assert ToolError.model_validate_json(error.model_dump_json()) == error
    with pytest.raises(ValidationError):
        ToolError.model_validate({"code": "timeout", "message": " "})
