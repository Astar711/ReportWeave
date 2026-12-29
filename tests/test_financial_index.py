"""不依赖私有财报、网络或生产库的财务事实与概念绑定回归。"""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from reportweave.agent.tools.report_tools import _to_hit
from reportweave.application.verification.registry import FactRegistry
from reportweave.domain.chunks import Chunk, RowEvidence, TableChunkContent
from reportweave.domain.documents import ReportIdentity
from reportweave.domain.finance.ontology import Ontology, ontology
from reportweave.domain.parsed_documents import SourceLocation, TableCell
from reportweave.domain.report_scope import ReportScope, ReportVersionConflict, ScopedReport
from reportweave.domain.requirements import FactRequirement, TaskRequirements
from reportweave.rag.offline.indexing.facts import observations
from reportweave.rag.online.context.chunk_reader import DocumentChunks
from reportweave.rag.online.financial import FinancialSession
from reportweave.rag.online.report_search import OnlineSettings, ReportSearch

SCOPE = ReportScope("idx", (ScopedReport("000858", 2025, "v"),))


def task(*terms, basis="合并", year=2025, question=None):
    return TaskRequirements(original_question=question or "、".join(terms), answer_mode="structured",
                            operations={"numeric"}, facts=[
        FactRequirement(id=str(i), stock_code="000858", year=year, report_year=2025,
                        basis=basis, metric=term.split("项下的")[-1], source=term)
        for i, term in enumerate(terms)
    ])


def sample():
    def source(y):
        return SourceLocation(pdf_page=6, bbox=(0, y, 500, y+10))

    def build(key, position, parent):
        page = source(position*10)
        cells = tuple(TableCell(row_index=position, column_index=j, text=value, source=page, row_source=page)
                      for j, value in enumerate(("利息收入", "1,000.12", "-30.60")))
        parent_cell = TableCell(row_index=position-1, column_index=0, text=parent,
                                source=source(position*10-10))
        content = TableChunkContent(title="合并利润表", unit="元", cells=cells,
                                    title_source=source(10), unit_source=source(20))
        origin = Chunk(document_version_id="v", chunk_id="parent"+key, kind="table", usage="reference_only",
                       table=content.model_copy(update={"cells":(parent_cell,*cells)}),
                       sources=(page,), text=parent)
        row = RowEvidence(parent_chunk_id=origin.chunk_id, scope="合并", source=page, label="利息收入",
                          years=(2025,2024), amounts=("1,000.12","-30.60"))
        child = Chunk(document_version_id="v", chunk_id=key, kind="table", sources=(page,), row_evidence=row,
                      usage="evidence",
                      text="利息收入 | 2025年度：1,000.12 | 2024年度：-30.60", table=content)
        return origin, child

    return SimpleNamespace(document_version_id="v", report_identity=ReportIdentity(
        stock_code="000858", report_year=2025, report_type="annual_report_full"),
        chunks=(*build("a", 5, "一、营业总收入"), *build("b", 12, "财务费用")))


@pytest.fixture()
def index():
    artifact = sample()
    records = tuple(observations(artifact))
    def lookup(document, fiscal_year, metric, concept, basis):
        return tuple(r for r in records if r.document == document and r.basis == basis
                     and r.fiscal_year == fiscal_year and (r.concept == concept if concept else r.metric == metric))
    store = Mock()
    store.lookup.side_effect = lookup
    return store, DocumentChunks(artifact.chunks, {c.chunk_id:i for i,c in enumerate(artifact.chunks)})


def retrieve(index, session, limit=5, *, fits=lambda _:True):
    store, doc = index
    return session.combine(store, doc, "v", [doc.get("a")], limit, fits)


def test_separate_same_amount_same_label_same_year():
    entries = list(observations(sample()))
    assert len(entries) == len({r.key for r in entries}) == 4
    assert {r.concept for r in entries} == {"finance_interest", "operating_interest"}
    assert {r.amount for r in entries} == {Decimal("1000.12"), Decimal("-30.60")}
    assert all(r.parent_source and r.report_year == 2025 for r in entries)


@pytest.mark.parametrize("fault", ["missing", "amount", "label", "year", "scope", "unit", "column"])
def test_invalid_origin_is_not_published(fault):
    data = sample()
    _, row, _, _ = data.chunks
    if fault == "missing":
        data.chunks = data.chunks[1:]
    elif fault == "amount":
        row.table.cells[-1].text = "30.60"
    elif fault == "year":
        row.row_evidence.years = (2024,2023)
    elif fault == "label":
        row.row_evidence.label = "其他收益"
    elif fault == "scope":
        row.row_evidence.scope = "母公司"
    elif fault == "unit":
        row.table.unit = "万元"
    else:
        row.table.cells[-1].column_index = 1
    with pytest.raises(ValueError):
        tuple(observations(data))


@pytest.mark.parametrize("mode,query", [("facts","财务费用项下的利息收入"), ("ontology","利息收入"),
                                         ("ontology","财务费用和利息收入")])
def test_unqualified_duplicates_block_rank_based_binding(index, mode, query):
    session = FinancialSession(mode, SCOPE, task("利息收入", question=query))
    retrieve(index, session, 1)
    assert session.conflicts == {"0"} and not session.matches


def test_bind_two_same_name_facts_by_requirement_and_recheck_citation(index):
    session = FinancialSession("ontology", SCOPE, task("财务费用项下的利息收入","营业总收入项下的利息收入",year=2024))
    rows = retrieve(index, session)
    assert len(rows) == 2 and session.matches == {"0":("v","b"),"1":("v","a")}
    hits = {("v",c.chunk_id):_to_hit(c) for c in rows}
    registry = FactRegistry(SCOPE, hits, bindings=session.matches)
    result = registry.candidate(session.task, parents={i:c.parent for i,c in session.concepts.items()})
    assert [f.citation.chunk_id for f in result.facts] == ["b","a"]
    assert "财务费用项下" in result.text and "营业总收入项下" in result.text
    assert session.accepts(result)
    wrong = result.facts[0].model_copy(update={"citation":result.facts[1].citation})
    assert not session.accepts(result.model_copy(update={"facts":(wrong,)}))


@pytest.mark.parametrize("metric,expected", [("营收","营业收入"), ("总营收","营业总收入"),
                                              ("归母净利","归属于母公司股东的净利润"),
                                              ("扣非归母净利润","扣非归母净利润"), ("净利润","净利润")])
def test_controlled_aliases_only(metric, expected):
    original = task(metric)
    session = FinancialSession("ontology", SCOPE, original)
    assert session.task.facts[0].metric == expected
    assert original.facts[0].metric == metric
    assert FinancialSession("facts", SCOPE, original).task == original


@pytest.mark.parametrize("term,basis", [("归母净利","母公司"),("经营现金流","合并"),("利润","合并")])
def test_ambiguity_and_contradiction_are_not_synonyms(index, term, basis):
    s = FinancialSession("ontology", SCOPE, task(term, basis=basis))
    retrieve(index, s)
    assert s.conflicts == {"0"}
    index[0].lookup.assert_not_called()


@pytest.mark.parametrize("mode", ["facts","ontology"])
def test_authorization_before_lookup_and_conflict_count(index, mode):
    empty = FinancialSession(mode, ReportScope("idx", ()), task("利息收入"))
    with pytest.raises(PermissionError):
        retrieve(index, empty)
    duplicate = ReportScope("idx", (*SCOPE.reports, ScopedReport("000858", 2025, "v2")))
    with pytest.raises(ReportVersionConflict):
        retrieve(index, FinancialSession(mode, duplicate, task("利息收入")))
    index[0].lookup.assert_not_called()


def test_boundaries_and_fallback(index):
    session = FinancialSession("ontology", SCOPE, task("财务费用项下的利息收入"))
    assert [c.chunk_id for c in retrieve(index,session,1)] == ["b"]
    assert not retrieve(index,session,fits=lambda _:False)
    fallback = FinancialSession("facts", SCOPE, task("未覆盖科目"))
    assert [c.chunk_id for c in retrieve(index,fallback)] == ["a"]
    assert not fallback.matches and not fallback.conflicts


@pytest.mark.parametrize("field,value", [("document","other"), ("basis","母公司"),
                                         ("amount",Decimal("0")), ("fiscal_year",2024), ("parent","营业总收入")])
def test_corrupt_fact_never_becomes_evidence(index, field, value):
    record = list(observations(sample()))[2]
    index[0].lookup.side_effect = None
    index[0].lookup.return_value = (record.model_copy(update={field:value}),)
    with pytest.raises(ValueError):
        retrieve(index, FinancialSession("ontology", SCOPE, task("财务费用项下的利息收入")))


def test_invalid_catalog_fails_closed():
    raw = ontology().model_dump(mode="json")
    raw["concepts"][0]["aliases"].append("营业总收入")
    with pytest.raises(ValueError, match="别名冲突"):
        Ontology.model_validate(raw)


def test_real_search_path_can_supply_row_when_both_retrievers_miss(index):
    store, doc = index
    reader = Mock(index_version_id="idx")
    reader.read.return_value = doc
    keywords, vectors, tokenizer, embedder = Mock(), Mock(), Mock(), Mock()
    tokenizer.tokenize.side_effect = str.split
    keywords.search.return_value = vectors.search.return_value = ()
    embedder.embed.return_value = [(1.,0.)]
    service = ReportSearch(reader, tokenizer, embedder, keywords, vectors, None,
                           OnlineSettings(), lambda _:True, facts=store)
    params = dict(index_version_id="idx",document_version_id="v",query="利息收入",limit=1)
    assert not service(**params)
    store.lookup.assert_not_called()
    session = FinancialSession("ontology", SCOPE, task("财务费用项下的利息收入"))
    result, = service(**params, financial=session)
    assert result.chunk_id == "b"
    assert session.trace == [{"id":"0","concept":"finance_interest","count":1}]
    reader.read.reset_mock()
    with pytest.raises(ValueError):
        service(**dict(params, index_version_id="old"), financial=session)
    with pytest.raises(PermissionError):
        service(**dict(params, document_version_id="other"), financial=session)
    reader.read.assert_not_called()


def test_monetary_scale_and_raw_unit_are_round_trippable():
    from test_statement_continuation import inputs
    from reportweave.rag.offline.chunking.rows import verified_rows
    parent, lines, tail = inputs(unit="千元")
    row, = verified_rows(parent, 2025, lines, tail)
    a = sample()
    a.chunks = (parent,row)
    current, prior = observations(a)
    assert current.raw=="12.34" and current.multiplier==1000 and current.amount==Decimal("12340.00")
    assert prior.amount==Decimal("-2500.00") and prior.source.pdf_page==7
    assert {c.pdf_page for c in current.context}=={6}
    assert current.concept=="net_profit"


def test_concept_requires_matching_statement_and_scope():
    catalog=ontology()
    assert catalog.identify("净利润", "cash_flow","合并",None) is None
    assert catalog.identify("归属于母公司股东的净利润","income_statement","母公司",None) is None
    assert catalog.identify("利息收入","income_statement","合并",None) is None
    assert catalog.identify("经营现金流","cash_flow","合并",None) is None
    assert catalog.identify("营收","income_statement","合并",None) is None


def test_follow_up_fills_missing_rows_when_budget_is_one(index):
    session = FinancialSession("ontology", SCOPE, task("财务费用项下的利息收入", "营业总收入项下的利息收入"))
    assert [c.chunk_id for c in retrieve(index, session, 1)] == ["b"]
    assert [c.chunk_id for c in retrieve(index, session, 1)] == ["a"]
    assert len(session.matches) == 2


def test_empty_report_preserves_legacy_search_without_inventing_facts():
    assert not list(observations(SimpleNamespace(chunks=(), report_identity=None)))
    artifact = sample()
    artifact.report_identity = None
    with pytest.raises(ValueError, match="年报身份"):
        list(observations(artifact))


def test_reference_only_row_cannot_seed_the_index():
    artifact = sample()
    artifact.chunks[1].usage = "reference_only"
    with pytest.raises(ValueError):
        list(observations(artifact))


def test_conflict_discards_proposed_answer_and_citations(index):
    from reportweave.application.verification.verifier import DefaultAnswerVerifier, Review
    session = FinancialSession("ontology", SCOPE, task("利息收入"))
    retrieve(index, session, 1)
    review = Review(session.task, SCOPE, DefaultAnswerVerifier(compose=Mock()))
    review.financial = session
    run = SimpleNamespace(answer="利息收入为1000.12元。")
    assert review._evaluate(run).status == "pass"
    assert review.state.route == "clarification"
    assert not review.delivery.facts
    assert "1000" not in str(review.delivery) and "财务费用" in str(review.delivery)
