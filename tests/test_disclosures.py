"""合成回归只证明程序约束，真实年报对照在本机独立运行。"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from reportweave.agent.tools.contracts import ReportSearchHit, SearchReportResult
from reportweave.application.answering.assembler import assemble
from reportweave.application.verification.disclosures import check_disclosures, missing_version
from reportweave.application.verification.tasks import classify
from reportweave.application.verification.verifier import DefaultAnswerVerifier
from reportweave.domain.answers import Answer, Citation, Fact
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.requirements import ComparisonRequirement, FactRequirement, TaskRequirements
from reportweave.rag.offline.chunking.rows import verified_rows

SCOPE = ReportScope("pub", (ScopedReport("000001", 2023, "v1"), ScopedReport("000001", 2024, "v2")))
PROOF = "2023年度合并营业成本前期差错更正追溯重述后金额为1,234.50元。"


def need(id="later", report=2024, disclosure="restated"):
    return FactRequirement(id=id, metric="营业成本", year=2023, report_year=report, unit="元",
                           stock_code="000001", basis="合并", source="营业成本", disclosure=disclosure)


def hit(v, key, text, usage="evidence"):
    return ReportSearchHit(document_version_id=v, chunk_id=key, text=text, usage=usage, sources=[{"pdf_page": 7}])


def amount(id="later", doc="v2", value="1234.50"):
    quote = f"2023年合并营业成本为{value}元"
    return Fact(id=id, metric="营业成本", basis="合并", year=2023, value=value, unit="元",
                citation=Citation(document_version_id=doc, chunk_id="c"+id, pdf_page=7, quote=quote))


def verify(task, answer, *notes, scope=SCOPE):
    hits = [hit(f.citation.document_version_id, f.citation.chunk_id, f.citation.quote) for f in answer.facts]
    content = SearchReportResult(hits=[*hits, *notes]).model_dump_json()
    run = SimpleNamespace(tool_exchanges=lambda: [({"name": "search_report_content"},
                                                   SimpleNamespace(status="success", content=content))])
    deliveries = []
    result = DefaultAnswerVerifier().verify(task, answer, run, scope, prepared=deliveries)
    return result, deliveries


@pytest.mark.parametrize("word,mode,year", [
    ("2023年原报", "annual", 2023), ("按次年年报", "comparative", 2024),
    ("重述后金额", "restated", None), ("追溯调整后", "adjusted", None),
    ("调整前", "before", None), ("最初发布", "edition", None), ("截至2025年最新", "edition", None),
])
def test_question_preserves_requested_column(word, mode, year):
    original = TaskRequirements(original_question=word+"的营业成本是多少", facts=[need(report=None, disclosure=None)])
    req, = classify(original).facts
    assert (req.disclosure, req.report_year) == (mode, year)
    assert original.facts[0].report_year is None


@pytest.mark.parametrize("mode,proof", [
    ("restated", PROOF), ("adjusted", "2023年合并口径营业成本追溯调整后为1234.50元。"),
    ("before", "调整前的2023年合并营业成本为1,234.50元。")
])
def test_authorized_note_is_separately_cited(mode, proof):
    task = TaskRequirements(original_question="营业成本", facts=[need(disclosure=mode)])
    result, deliveries = verify(task, Answer(text="见原文", facts=[amount()]), hit("v2", "note", proof))
    assert result.status == "pass"
    delivery, = deliveries
    assert {r.chunk_id for r in delivery.citations} == {"note", "clater"}
    assert "2024年报 PDF 第7页" in delivery.text
    assert delivery.facts[0].restated is None


@pytest.mark.parametrize("note", [
    None, hit("v1","n",PROOF), hit("hidden","n",PROOF), hit("v2","n",PROOF,"reference_only"),
    hit("v2","n",PROOF.replace("2023","2022")), hit("v2","n",PROOF.replace("合并","母公司")),
    hit("v2","n",PROOF.replace("营业成本","销售费用")), hit("v2","n",PROOF.replace("1,234","1,235")),
    hit("v2","n",PROOF.replace("元","万元")), hit("v2","n",PROOF.replace("重述后","调整后")),
    hit("v2","n","未发生重述。"), hit("v2","n","会计政策变更，列报于营业成本，并进行追溯调整。"),
    hit("v2","n",PROOF + PROOF.replace("234","333")),
])
def test_later_column_needs_direct_restatement_proof(note):
    task = TaskRequirements(original_question="重述后金额", facts=[need()])
    result, deliveries = verify(task, Answer(text="列示金额", facts=[amount()]), *([note] if note else []))
    assert result.status == "repair" and not deliveries


@pytest.mark.parametrize("mode,report", [("annual",2024), ("comparative",2023), ("edition",2024)])
def test_incompatible_source_is_blocked(mode, report):
    task = TaskRequirements(original_question="营业成本", facts=[need(report=report, disclosure=mode)])
    answer = Answer(text="列示金额", facts=[amount(doc="v2" if report==2024 else "v1")])
    assert check_disclosures(task, answer, {}, SCOPE).problem


def versions():
    return TaskRequirements(original_question="比较原报和次年年报", answer_mode="structured",
        facts=[need("original", 2023, "annual"), need(disclosure="comparative")],
        comparisons=[ComparisonRequirement(left="later", right="original", operation="difference")])


def test_disclosure_delta_signed_and_sources_are_both_required():
    task = versions()
    answer = Answer(text="核对披露", facts=[amount("original","v1","1240.95"),amount()])
    result, deliveries = verify(task, answer)
    assert result.status == "pass"
    item, = deliveries
    assert item.computation_records[0].result == Decimal("-6.45")
    assert item.computation_records[0].operand_fact_ids == ("later","original")
    assert "2024年报减2023年报" in item.text and "披露差额" in item.text and "增长率" not in item.text
    for scope in (ReportScope("pub", SCOPE.reports[:1]), ReportScope("pub", SCOPE.reports[1:]),
                  ReportScope("pub", (*SCOPE.reports, ScopedReport("000001", 2024, "corrected")))):
        assert missing_version(task, scope)
        assert verify(task, answer, scope=scope)[0].status != "pass"


def test_equal_amount_and_mismatched_roles_do_not_bypass_origin_checks():
    task = versions()
    assert verify(task, Answer(text="核对", facts=[amount("original","v1"),amount()]))[0].status == "pass"
    with pytest.raises(ValueError):
        assemble(Answer(text="错引", facts=[amount("original","v2"),amount()]), task)
    for field, value in [("basis","母公司"), ("year",2022), ("stock_code","000002")]:
        a,b=task.facts
        changed=task.model_copy(update={"facts": (a,b.model_copy(update={field:value}))})
        with pytest.raises(ValueError):
            assemble(Answer(text="核对", facts=[amount("original","v1"),amount()]), changed)
    wrong = task.comparisons[0].model_copy(update={"operation":"growth"})
    with pytest.raises(ValueError):
        assemble(Answer(text="增长", facts=[amount("original","v1"),amount()]),
                 task.model_copy(update={"comparisons":(wrong,)}))


def test_amount_change_does_not_confirm_restatement():
    result, _ = verify(versions(), Answer(text="该科目已经重述", facts=[amount("original","v1","99.00"),amount()]))
    assert result.status == "repair"


@pytest.mark.parametrize("doc,metric,ok", [("v2","营业成本",True), ("v1","营业成本",False),
                                           ("v2","管理费用",False), (None,None,False)])
def test_policy_explanation_requires_separate_later_note(doc, metric, ok):
    refs, notes = [], []
    if doc:
        quote = f"会计政策变更，将有关金额改列至{metric}并追溯调整。"
        refs.append(Citation(document_version_id=doc, chunk_id="policy", pdf_page=7, quote=quote))
        notes.append(hit(doc, "policy", quote))
    candidate = Answer(text="根据会计政策变更追溯调整。", citations=refs,
                       facts=[amount("original","v1","99.00"),amount()])
    result, _ = verify(versions(), candidate, *notes)
    assert (result.status == "pass") == ok


@pytest.mark.parametrize("fault", [None, "preparer", "extra_unit", "shift", "combined", "headers", "repeat", "missing"])
def test_same_page_missing_row_anchor_requires_cell_geometry(fault):
    from test_statement_continuation import inputs, line
    from reportweave.domain.parsed_documents import SourceLocation
    parent, lines, tail = inputs(unit="元")
    t = parent.table
    t.continuation_of = None
    for cell, x in zip(t.cells, [70,290,440]):
        cell.source = SourceLocation(pdf_page=6, bbox=(x,260,x+70,278))
    row = tail[0]
    words = [(a,264,b,274,w) for a,_,b,_,w in row[3]]
    lines.append((row[0], set(), (70,264,480,274), words))
    if fault=="shift":
        t.cells[1].source.bbox=(290,280,360,298)
    if fault=="combined":
        t.cells[0].source.bbox=(70,260,320,278)
    if fault=="headers":
        lines[3]=(*lines[3][:3], [])
    if fault=="repeat":
        lines.append(lines[-1])
    if fault=="missing":
        t.cells[1].source.bbox=None
    if fault in ("preparer", "extra_unit"):
        lines.insert(1,line(181,"编制单位：测试股份有限公司" + ("单位：万元" if fault=="extra_unit" else "")))
    rows=verified_rows(parent, 2025, lines)
    assert len(rows) == int(fault in (None,"preparer"))
    if rows:
        assert rows[0].row_evidence.source.bbox==(70,264,480,274)


@pytest.mark.parametrize("issue", [None, "missing", "wrong", "page", "conflict"])
def test_verified_parent_proof_works_without_ontology(issue):
    from reportweave.application.verification.disclosures import unproved_parent
    from reportweave.agent.tools.report_tools import _to_hit
    from reportweave.application.verification.registry import FactRegistry
    from reportweave.rag.offline.indexing.facts import row_parents
    from test_financial_index import sample, task, SCOPE as scoped
    data = sample()
    owner, child = data.chunks[2:]
    if issue == "missing":
        owner.table.cells[0].source.bbox = None
    if issue == "page":
        owner.table.cells[0].source.pdf_page = 1
    if issue == "conflict":
        cell = owner.table.cells[0].model_copy(update={"text":"营业总收入"})
        owner.table.cells = (*owner.table.cells, cell)
    child.row_parent = row_parents(data).get(child.chunk_id)
    hits = {("v", child.chunk_id): _to_hit(child)}
    goal = task("营业总收入项下的利息收入" if issue == "wrong" else "财务费用项下的利息收入")
    candidate = FactRegistry(scoped, hits).candidate(goal)
    assert unproved_parent(goal, candidate, hits, None) == (issue is not None)
    if not issue:
        assert "财务费用项下" in candidate.text
