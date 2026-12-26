import pytest

from reportweave.agent.tools.contracts import ReportSearchHit
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.application.verification.evidence import check_amounts, check_evidence
from reportweave.domain.answers import Answer, Citation, Fact


@pytest.mark.parametrize("change", ["ok", "doc", "chunk", "page", "text", "metric", "value", "year"])
def test_citation_and_claim(change):
    scope = ReportScope("i", (ScopedReport("000858", 2024, "d"),))
    text = "2024年营业收入为100元"
    hit = ReportSearchHit(document_version_id="d", chunk_id="c", text=text, sources=[dict(pdf_page=3)],
                          usage="evidence")
    ref = Citation(document_version_id="other" if change == "doc" else "d",
                   chunk_id="fake" if change == "chunk" else "c", pdf_page=4 if change == "page" else 3,
                   quote="伪造" if change == "text" else text)
    fact = Fact(id="f1", metric="净利润" if change == "metric" else "营业收入",
                year=2023 if change == "year" else 2024, value=99 if change == "value" else 100,
                unit="元", citation=ref)
    errors = check_evidence(Answer(text="回答", facts=[fact]), {("d", "c"): hit}, scope)
    assert bool(errors) == (change != "ok")


def test_plain_amount_requires_grounding():
    from reportweave.application.verification.evidence import check_amounts

    assert check_amounts(Answer(text="净利润999万元"), ())
    assert not check_amounts(Answer(text="相差1亿元"), ("差额为10000万元",))


@pytest.mark.parametrize("text, calculation", [
    ("相差 **1.5** 千元", "差额为1500元"),
    ("增长 12.5％", "增长12.5%"),
    ("下降 3%", "下降3％"),
])
def test_display_unit_grounding(text, calculation):
    """正文和局限说明都需依据，等价单位可通过。"""
    assert check_amounts(Answer(text=text), ())
    assert check_amounts(Answer(text="说明", limitations=(text,)), ())
    assert not check_amounts(Answer(text=text), (calculation,))


def test_reference_only_not_accepted():
    scope = ReportScope("i", (ScopedReport("000858", 2024, "d"),))
    ref = Citation(document_version_id="d", chunk_id="c", pdf_page=3, quote="资料")
    hit = ReportSearchHit(document_version_id="d", chunk_id="c", text="资料", sources=[dict(pdf_page=3)],
                          usage="reference_only")
    assert check_evidence(Answer(text="回答", citations=[ref]), {("d", "c"): hit}, scope)


def test_prior_year_requires_explicit_period_in_quote():
    scope = ReportScope("i", (ScopedReport("000858", 2025, "d"),))
    hit = ReportSearchHit(document_version_id="d", chunk_id="c", text="2024年营业收入100元",
                          sources=[dict(pdf_page=1)], usage="evidence")
    for quote in ("2024年营业收入100元", "营业收入100元"):
        ref = Citation(document_version_id="d", chunk_id="c", pdf_page=1, quote=quote)
        fact = Fact(id="f1", metric="营业收入", year=2024, value=100, unit="元", citation=ref)
        errors = check_evidence(Answer(text="回答", facts=[fact]), {("d", "c"): hit}, scope)
        assert bool(errors) == ("2024" not in quote)


def test_markdown_cannot_hide_unsupported_amount():
    """强调符号不能切断金额与单位的关联。"""
    assert check_amounts(Answer(text="增长 **999**%"), ())
    assert check_amounts(Answer(text="营收 **123.45** 亿元"), ())
