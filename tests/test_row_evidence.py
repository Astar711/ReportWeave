"""行级证据从 PDF 到验收的正反例，运行不依赖私有年报。"""

import pytest

from reportweave.agent.tools.report_tools import _to_hit
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.application.verification.evidence import check_evidence
from reportweave.domain.answers import Answer, Citation, Fact
from reportweave.domain.chunks import Chunk
from reportweave.rag.offline.chunking.rows import verified_rows


@pytest.fixture
def sample():
    source = dict(pdf_page=6, bbox=(3., 40., 90., 50.))
    columns = [dict(column_index=0, role="item", status="recognized")]
    columns.extend(dict(column_index=i, role="period", status="recognized", fiscal_year=y)
                   for i, y in enumerate((2024, 2023), 1))
    cells = [dict(row_index=1, column_index=i, text=s, source=dict(pdf_page=6), row_source=source)
             for i, s in enumerate(("其中：营业收入", "1,200.30", "900.40"))]
    table = dict(title="合并利润表", title_source=dict(pdf_page=6), cells=cells,
                 metadata=dict(statement_type="income_statement", scope="consolidated",
                               measure=dict(unit="元", multiplier=1), columns=columns))
    chunk = Chunk(chunk_id="parent", document_version_id="doc", kind="table", usage="reference_only",
                  text="表格", sources=[source], table=table)
    lines = [(s, set(), source["bbox"]) for s in ("合并利润表", "单位：元", "项目2024年度2023年度",
                                                 "其中：营业收入1,200.30900.40")]
    return chunk, lines


@pytest.mark.parametrize("case", ["swap", "header", "unit", "scope", "duplicated", "box", "missing",
                                  "span", "conflict", "page", "title", "truncated"])
def test_reject_ambiguous_or_misaligned_rows(sample, case):
    chunk, lines = sample
    t = chunk.table
    if case == "swap":
        lines[-1] = ("其中：营业收入900.401,200.30", set(), lines[-1][2])
    elif case == "header":
        lines[2] = ("项目2023年度2024年度", set(), None)
    elif case == "unit":
        lines[1] = ("单位：万元", set(), None)
    elif case == "scope":
        t.metadata.scope = "parent_company"
    elif case == "duplicated":
        lines.append(lines[-1])
    elif case == "box":
        lines[-1] = (lines[-1][0], set(), (0., 1., 2., 3.))
    elif case == "missing":
        t.cells[-1].row_source = None
    elif case == "span":
        t.cells[-1].column_span = 2
    elif case == "conflict":
        t.metadata.columns[1].status = "conflict"
    elif case == "page":
        t.title_source.pdf_page = 7
    elif case == "title":
        lines[0] = ("母公司利润表", set(), None)
    else:
        t.cells[0].text = "费用（含"
        lines[-1] = ("费用（含1,200.30900.40", set(), lines[-1][2])
    assert not verified_rows(chunk, 2024, lines)


@pytest.mark.parametrize("case", ["ok", "prior", "year", "wrong_value", "basis", "metric", "quote", "unit",
                                  "page", "restated", "unknown_basis"])
def test_only_matching_year_and_metric_pass(sample, case):
    parent, lines = sample
    row, = verified_rows(parent, 2024, lines)
    assert parent.usage == "reference_only" and row.usage == "evidence"
    assert row.row_evidence.parent_chunk_id == parent.chunk_id and row.table.currency is None
    hit = _to_hit(row)
    ref = Citation(document_version_id="doc", chunk_id=row.chunk_id, pdf_page=5 if case == "page" else 6,
                   quote="1,200.30" if case == "quote" else row.text.splitlines()[-1])
    fact = Fact(id="f1", metric="营业总收入" if case == "metric" else "营业收入",
                year=2023 if case in ("year", "prior") else 2024,
                value="900.40" if case in ("prior", "wrong_value") else "1200.30",
                basis={"basis": "母公司", "unknown_basis": None}.get(case, "合并"),
                restated=False if case == "restated" else None,
                unit="万元" if case == "unit" else "元", citation=ref)
    scope = ReportScope("index", (ScopedReport("000858", 2024, "doc"),))
    errors = check_evidence(Answer(text="核验", facts=[fact]), {("doc", row.chunk_id): hit}, scope)
    assert bool(errors) == (case not in ("ok", "prior"))


@pytest.mark.parametrize("prior_value,company,expected", [
    ("900.40", "000858", True), ("900.41", "000858", False), ("900.40", "600519", False)])
def test_comparative_disclosure(sample, prior_value, company, expected):
    """只有同企业同一行比较列与基期值相符时才允许跨期计算。"""
    from reportweave.application.answering.assembler import assemble
    from reportweave.application.verification.evidence import comparative_rows, check_lineage
    from reportweave.domain.requirements import TaskRequirements

    parent, lines = sample
    row, = verified_rows(parent, 2024, lines)
    hit = _to_hit(row)
    scope = ReportScope("idx", (ScopedReport("000858", 2024, "doc"), ScopedReport(company, 2023, "old")))
    ref = Citation(document_version_id="doc", chunk_id=row.chunk_id, pdf_page=6, quote=row.text.splitlines()[-1])
    current = Fact(id="a", metric="营业收入", year=2024, value="1200.30", unit="元", basis="合并", citation=ref)
    prior = Fact(id="b", metric="营业收入", year=2023, value=prior_value, unit="元", basis="合并",
                 citation=ref.model_copy(update={"document_version_id":"old"}))
    answer = Answer(text="增长999%", facts=[current,prior], table=["b","a"])
    task = TaskRequirements(original_question="增长率", facts=[
        dict(id=f.id, stock_code="000858", year=f.year, metric=f.metric, source="原问") for f in answer.facts],
        comparisons=[dict(left="a", right="b", operation="growth")])
    proofs = comparative_rows(answer, task, {("doc",row.chunk_id):hit}, scope)
    assert bool(proofs) == expected
    delivery = assemble(answer, task, proofs=proofs)
    assert not check_lineage(answer, delivery, task, proofs)
    assert all(f.restated is None for f in delivery.facts)
    if expected:
        assert delivery.computation_records[0].comparative_row == ref.quote
        assert "33.31%" in delivery.text
    else:
        assert not delivery.computation_records and "999%" not in delivery.text
        assert "限制：" in delivery.text and len(delivery.table) == 2
