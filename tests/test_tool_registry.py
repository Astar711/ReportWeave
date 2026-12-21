import json
from unittest.mock import Mock

import pytest
from langchain_core.utils.function_calling import convert_to_openai_tool

from reportweave.agent.tools.registry import build_report_tools
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.chunks import Chunk

SCOPE = ReportScope("idx", (ScopedReport("000858", 2024, "a"),))
ARGS = {"stock_code": "000858", "report_year": 2024, "query": "营业收入"}


def test_model_schemas_hide_dependencies():
    service = Mock()
    functions = [convert_to_openai_tool(tool)["function"] for tool in build_report_tools(SCOPE, service)]
    assert [f["name"] for f in functions] == ["list_reports", "search_report_content"]
    assert all(f["description"] for f in functions)
    directory, search = [f["parameters"] for f in functions]
    assert directory["properties"] == {}
    assert set(search["properties"]) == set(ARGS) | {"limit"}
    assert set(search["required"]) == set(ARGS)
    service.assert_not_called()


def test_closures_keep_separate_scopes():
    service = Mock(return_value=[])
    directory, search = build_report_tools(SCOPE, service, company_names={"000858": "五粮液"})
    other_directory, other_search = build_report_tools(ReportScope("other", ()), service)
    assert json.loads(other_directory.invoke({})) == {"companies": []}
    assert json.loads(other_search.invoke(ARGS))["code"] == "forbidden"
    assert json.loads(directory.invoke({}))["companies"][0]["company_name"] == "五粮液"
    service.assert_not_called()
    assert json.loads(search.invoke(ARGS)) == {"hits": []}
    service.assert_called_once_with(index_version_id="idx", document_version_id="a", query="营业收入", limit=5)


@pytest.mark.parametrize("index,args", [
    (0, {"scope": "secret"}), (1, {**ARGS, "document_version_id": "secret"}),
    (1, {**ARGS, "limit": 21}), (1, {**ARGS, "report_year": "2024"}),
])
def test_invalid_input_cannot_reach_service(index, args):
    service = Mock()
    output = build_report_tools(SCOPE, service)[index].invoke(args)
    assert json.loads(output)["code"] == "invalid_input"
    assert "secret" not in output
    service.assert_not_called()


def test_tool_call_returns_correlated_evidence():
    chunk = Chunk(chunk_id="c", document_version_id="a", kind="text", text="营业收入",
                  sources=[{"pdf_page": 1}], usage="evidence")
    _, search = build_report_tools(SCOPE, Mock(return_value=[chunk]))
    message = search.invoke({"type": "tool_call", "id": "tc1", "name": search.name, "args": ARGS})
    assert message.tool_call_id == "tc1"
    assert json.loads(message.content)["hits"][0]["chunk_id"] == "c"


@pytest.mark.parametrize("service", [Mock(side_effect=RuntimeError("secret")), Mock(return_value=[None])])
def test_failures_are_sanitized(service):
    output = build_report_tools(SCOPE, service)[1].invoke(ARGS)
    assert json.loads(output)["code"] == "execution_failed"
    assert "secret" not in output
