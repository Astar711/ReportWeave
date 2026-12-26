from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langchain_core.messages import ToolMessage
from pydantic import ValidationError

from reportweave.agent.tools.contracts import ReportSearchHit, SearchReportResult
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.application.verification.verifier import DefaultAnswerVerifier, Review
from reportweave.domain.answers import Answer
from reportweave.domain.requirements import TaskRequirements


def exchange(version, year, text, usage):
    hit = ReportSearchHit(document_version_id=version, chunk_id="c", text=text, usage=usage,
                          sources=[dict(pdf_page=5)], table_title="合并利润表")
    call = dict(name="search_report_content", args=dict(stock_code="000858", report_year=year, query="营业收入"))
    return call, ToolMessage(tool_call_id='test', content=SearchReportResult(hits=(hit,)).model_dump_json())


@pytest.fixture
def case():
    task = TaskRequirements(original_question="比较营业收入并画图", deliverables=["chart"],
                            facts=[dict(id=k, stock_code="000858", year=y, metric="营业收入", source="营业收入")
                                   for k, y in (("a", 2023), ("b", 2024))],
                            comparisons=[dict(left="b", right="a", operation="difference")])
    scope = ReportScope("idx", (ScopedReport("000858", 2023, "old"), ScopedReport("000858", 2024, "new")))
    receipt = [exchange("old", 2023, "营业收入100元", "evidence"),
               exchange("new", 2024, "营业收入 | 200 | 100", "reference_only")]
    data = dict(text="部分待核验", facts=[dict(id="a", metric="营业收入", year=2023, value=100, unit="元",
                citation=dict(document_version_id="old", chunk_id="c", pdf_page=5, quote="营业收入100元"))],
                pending_review=[dict(fact_id="b", document_version_id="new", chunk_id="c")])
    return task, scope, receipt, data


def test_pending_excluded_from_chart_and_calculation(case):
    task, scope, receipt, data = case
    review = Review(task, scope, DefaultAnswerVerifier())
    run = SimpleNamespace(answer=Answer(**data).model_dump_json(), tool_exchanges=lambda: iter(receipt))
    assert review(run).status == "pass"
    delivery = review.delivery
    assert not delivery.chart and not delivery.calculations
    assert len(delivery.citations) == 1 and len(delivery.pending_review) == 1
    assert "100元" in delivery.text and "200" not in delivery.text


@pytest.mark.parametrize("bad", ["foreign", "unknown", "wrong_year", "missing", "unrelated", "conflict"])
def test_untrusted_material_is_rejected_before_judge(case, bad):
    task, scope, receipt, data = case
    if bad == "foreign":
        scope = ReportScope("idx", scope.reports[:1])
    elif bad == "unknown":
        data["pending_review"][0]["fact_id"] = "unknown"
    elif bad == "wrong_year":
        receipt[1][0]["args"]["report_year"] = 2023
    elif bad == "missing":
        data["pending_review"][0]["chunk_id"] = "invented"
    elif bad == "unrelated":
        receipt[1] = exchange("new", 2024, "其他信息", "reference_only")
    else:
        receipt.append(exchange("new", 2024, "营业收入100元", "reference_only"))
    judge = Mock()
    review = Review(task, scope, DefaultAnswerVerifier(judge))
    run = SimpleNamespace(answer=Answer(**data).model_dump_json(), tool_exchanges=lambda: iter(receipt))
    assert review(run).status == "repair" and review.delivery is None
    judge.assert_not_called()


@pytest.mark.parametrize("bad", ["chart", "table", "amount", "duplicate", "unavailable"])
def test_pending_is_not_a_fact(case, bad):
    data = case[-1]
    if bad == "chart":
        data["chart"] = dict(kind="bar", fact_ids=["a", "b"])
    elif bad == "table":
        data["table"] = ["b"]
    elif bad == "amount":
        data["pending_review"][0]["value"] = 200
    elif bad == "duplicate":
        data["pending_review"][0]["fact_id"] = "a"
    else:
        data.update(unavailable=["b"], limitations=["缺失"])
    with pytest.raises(ValidationError):
        Answer(**data)
