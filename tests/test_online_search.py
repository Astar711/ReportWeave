"""在线检索回归。使用真实 FTS、内存 Qdrant 和可控的本地模型替身。"""

from dataclasses import replace
from hashlib import sha256
from time import monotonic
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from qdrant_client import QdrantClient

from reportweave.agent.runtime.guards import CallControl, CancellationToken, RunStopped, current_control
from reportweave.agent.tools.contracts import SearchReportInput
from reportweave.agent.tools.report_tools import fits_search_result, search_report_content
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.chunks import Chunk
from reportweave.domain.indexes import IndexManifest
from reportweave.infrastructure.fts_store import FtsRecord, FtsStore
from reportweave.infrastructure.settings import OnlineSettings
from reportweave.infrastructure.vector_store import VectorHit, VectorRecord, VectorStore
from reportweave.interfaces.online import check_control
from reportweave.rag.offline.chunking.chunk_builder import ChunkArtifact
from reportweave.rag.online.context.assembler import assemble_evidence
from reportweave.rag.online.context.chunk_reader import ChunkReader, DocumentChunks
from reportweave.rag.online.context.expansion import expand_neighbors
from reportweave.rag.online.contracts import FusionCandidate, RankedCandidate, RetrievalHit
from reportweave.rag.online.query.processor import process_query
from reportweave.rag.online.retrieval.fusion import reciprocal_rank_fusion
from reportweave.rag.online.report_search import ReportSearch
from reportweave.reliability import Circuit, DependencyError, PartialSearch, allow_partial


def block(key, text, section="经营分析", page=2, usage="evidence"):
    return Chunk(chunk_id=key, document_version_id="doc", text=text, section_path=[section],
                 kind="text", sources=[dict(pdf_page=page)], usage=usage)


def document(*chunks):
    return DocumentChunks(chunks, {c.chunk_id: i for i, c in enumerate(chunks)})


def test_query_keeps_numbers_and_alias():
    tokenizer = Mock()
    tokenizer.tokenize.side_effect = str.split
    q = process_query("  ０００８５８  营收  ", tokenizer)
    assert q.lexical_tokens == ("000858", "营收", "营业收入")
    assert q.original_query.startswith("  ") and q.semantic_query == "000858 营收 营业收入"


def test_rrf_uses_rank_only_and_counts_channel_once():
    hits = [RetrievalHit("b", "dense", 1, 1), RetrievalHit("a", "dense", .5, 2),
            RetrievalHit("a", "bm25", -100, 1), RetrievalHit("a", "bm25", -1, 3)]
    a, b = reciprocal_rank_fusion(hits, k=60, limit=2)
    assert a.chunk_id == "a" and a.rrf_score == pytest.approx(1 / 61 + 1 / 62)
    assert b.bm25_rank is None


@pytest.fixture
def service(tmp_path):
    chunks = [block("z", "营业收入增长。"), block("a", "净利润上升。")]
    data = ChunkArtifact(document_version_id="doc", text_strategy_key="section", table_strategy_key="rows",
                         stats=dict(total_chunks=2, text_chunks=2, table_chunks=0, reference_only_chunks=0),
                         chunks=chunks).model_dump_json().encode()
    path = tmp_path / "chunks.json"
    path.write_bytes(data)
    artifact = dict(strategy={"key": "test"}, backend={"key": "test"}, location="test", record_count=2)
    manifest = IndexManifest(index_version_id="idx", built_at="2026-01-01T00:00:00Z",
                             inputs=[dict(document_version_id="doc", chunk_artifact_path=path,
                                          chunk_artifact_sha256=sha256(data).hexdigest(), chunk_count=2)],
                             lexical=artifact, vector=artifact)
    reader = ChunkReader(manifest, tmp_path)
    tokenizer = Mock()
    tokenizer.tokenize.side_effect = str.split
    encoder = Mock()
    encoder.embed.return_value = [(1., 0.)]
    fts = FtsStore(tmp_path / "lex.sqlite")
    fts.initialize()
    client = QdrantClient(":memory:")
    vectors = VectorStore(client, "test", dimension=2)
    vectors.initialize()
    for key, version, word, vector in [("a", "doc", "净利润", (.9, .1)), ("z", "doc", "营业收入", (0., 1.)),
                                       ("foreign", "other", "营业收入", (1., 0.))]:
        meta = dict(chunk_id=key, document_version_id=version, stock_code="000858", report_year=2024, usage="evidence")
        fts.write_batch([FtsRecord(tokens=(word,), **meta)])
        vectors.write_batch([VectorRecord(vector=vector, **meta)])
    model = Mock()
    model.rerank.side_effect = lambda query, cs: [float(c.chunk_id == "a") for c in cs]
    yield ReportSearch(reader, tokenizer, encoder, fts, vectors, model, OnlineSettings(), fits_search_result)
    client.close()


def run(service, **overrides):
    return service(**(dict(index_version_id="idx", document_version_id="doc", query="营收", limit=2) | overrides))


def test_both_routes_filtered_before_rerank_and_tool_projection(service):
    assert [c.chunk_id for c in run(replace(service, reranker=None))] == ["z", "a"]
    scope = ReportScope("idx", (ScopedReport("000858", 2024, "doc"),))
    params = SearchReportInput(query="营收", stock_code="000858", report_year=2024, limit=1)
    result = search_report_content(params, scope, service)
    assert [c.chunk_id for c in result.hits] == ["a"]
    assert result.hits[0].sources[0].pdf_page == 2
    assert service.reranker.rerank.call_count == 1
    assert search_report_content(params, ReportScope("idx", ()), service).code == "forbidden"
    assert service.reranker.rerank.call_count == 1


@pytest.mark.parametrize("changes", [dict(index_version_id="x"), dict(document_version_id="x"),
                                     dict(limit=True), dict(limit=21), dict(query="  "), dict(query="a" * 513)])
def test_invalid_request_stops_before_model(service, changes):
    with pytest.raises((KeyError, ValueError, ValidationError)):
        run(service, **changes)
    service.embedder.embed.assert_not_called()


def test_malformed_artifact_or_path_rejected(service, tmp_path):
    path = tmp_path / "chunks.json"
    path.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="摘要"):
        run(service)
    service.reader.root = tmp_path / "other"
    with pytest.raises(ValueError, match="目录"):
        run(service)


def test_unknown_candidate_never_reaches_reranker(service):
    with pytest.raises(KeyError):
        run(replace(service, vectors=Mock(search=Mock(return_value=[VectorHit("foreign", 1.)]))))
    service.reranker.rerank.assert_not_called()


@pytest.mark.parametrize("scores", [[1.0], [float("nan"), 0.]])
def test_bad_reranker_output_fails_closed(service, scores):
    service.reranker.rerank.side_effect = None
    service.reranker.rerank.return_value = scores
    with pytest.raises(ValueError, match="分数"):
        run(service)


def test_empty_and_failed_retrieval_are_distinct(service):
    assert run(service, query="！") == ()
    assert run(replace(service, vectors=Mock(search=Mock(return_value=[]))), query="其他") == ()
    service.reranker.rerank.assert_not_called()
    with pytest.raises(TimeoutError):
        run(replace(service, vectors=Mock(search=Mock(side_effect=TimeoutError))))


def guarded_query(service, **kwargs):
    binding = allow_partial.set(True)
    try:
        return run(service, **kwargs)
    finally:
        allow_partial.reset(binding)


@pytest.mark.parametrize("key", ["dense", "bm25", "rerank"])
def test_degrade_only_transient_errors_keep_authorized_rows(service, key):
    broken = Mock(search=Mock(side_effect=ConnectionResetError))
    if key == "dense":
        service = replace(service, vectors=broken)
    elif key == "bm25":
        service = replace(service, fts=broken)
    else:
        service.reranker.rerank.side_effect = TimeoutError
    result = guarded_query(service)
    assert isinstance(result, PartialSearch) and result.missing == (key,)
    assert result.chunks and {c.document_version_id for c in result.chunks} == {"doc"}
    if key == "rerank":
        assert [c.chunk_id for c in result.chunks] == ["z", "a"]
    with pytest.raises((TimeoutError, ConnectionError)):
        run(service)


def test_unavailable_and_corruption_never_become_partial_evidence(service):
    broken = Mock(search=Mock(side_effect=TimeoutError))
    with pytest.raises(DependencyError):
        guarded_query(replace(service, fts=broken, vectors=broken))
    with pytest.raises(DependencyError):
        guarded_query(replace(service, vectors=broken, mode="dense"))
    with pytest.raises(PermissionError):
        guarded_query(replace(service, fts=Mock(search=Mock(side_effect=PermissionError))))
    with pytest.raises(KeyError):
        guarded_query(replace(service, vectors=Mock(search=Mock(return_value=[VectorHit("foreign",1.)]))))
    service.reranker.rerank.side_effect = lambda *_: [float("nan"), 0.]
    with pytest.raises(ValueError, match="分数"):
        guarded_query(service)


def test_recovery_of_single_channel(service):
    clock = [0.]
    service.circuits["dense"] = Circuit(2, 4, lambda: clock[0])
    wrapper = Mock(side_effect=[TimeoutError(), TimeoutError(), [VectorHit("a", .9)]])
    degraded = replace(service, vectors=Mock(search=wrapper))
    for _ in range(3):
        assert guarded_query(degraded).missing == ("dense",)
    assert wrapper.call_count == 2
    clock[0] = 4.
    assert [c.chunk_id for c in guarded_query(degraded)] == ["a", "z"]
    assert wrapper.call_count == 3


def test_expansion_respects_section_usage_page_and_source_order():
    first = block("z", "收入增长主要由于")
    second = block("a", "销量增加。")
    assert expand_neighbors(second, document(first, second)) == (first,)
    for other in [block("b", "跨章", "风险"), block("b", "跨页", page=6),
                  block("b", "旁证", usage="reference_only")]:
        assert expand_neighbors(second, document(other, second)) == ()


def test_window_order_and_overlap():
    chunks = [block(str(i), f"第{i}句。") for i in range(9)]
    doc = document(*chunks)
    ranked = [RankedCandidate(chunks[i], FusionCandidate(str(i), 1, None, .1), None) for i in (7, 3, 1)]
    assert expand_neighbors(chunks[3], doc) == (chunks[2], chunks[4])
    result = assemble_evidence(ranked, doc, limit=8, expand=True, fits=fits_search_result)
    assert result == tuple(chunks[6:] + chunks[:5])
    assert assemble_evidence(ranked, doc, limit=3, expand=False, fits=fits_search_result) == (
        chunks[7], chunks[3], chunks[1])
    assert assemble_evidence(ranked, doc, limit=2, expand=True, fits=fits_search_result) == (
        chunks[7], chunks[3])


def test_assembly_preserves_provenance_and_budget():
    chunks = [block("a", "表格定位", usage="reference_only"), block("b", "表格定位", usage="reference_only"),
              block("c", "可引用证据。")]
    ranked = [RankedCandidate(c, FusionCandidate(c.chunk_id, 1, None, 0.1), None) for c in chunks]
    result = assemble_evidence(ranked, document(*chunks), limit=2, expand=True, fits=fits_search_result)
    assert result == (chunks[0], chunks[2])
    assert not fits_search_result([block("huge", "x" * 32000)])
    with pytest.raises(ValueError, match="预算"):
        assemble_evidence(ranked, document(*chunks), limit=2, expand=False, fits=lambda _: False)


def test_cancellation_and_timeout_before_inference(service):
    token = CancellationToken()
    binding = current_control.set(CallControl(monotonic() - 1, token))
    try:
        with pytest.raises(TimeoutError):
            run(replace(service, checkpoint=check_control))
        token.cancel()
        with pytest.raises(RunStopped):
            run(replace(service, checkpoint=check_control))
        service.embedder.embed.assert_not_called()
    finally:
        current_control.reset(binding)


def test_extractor_preserves_explicit_total_revenue():
    from reportweave.application.verification.requirements import extract_requirements
    from reportweave.domain.requirements import FactRequirement, TaskRequirements

    question = "000858在2024年的营业总收入是多少"
    raw = TaskRequirements(original_question=question, facts=(FactRequirement(
        id="f1", stock_code="000858", year=2024, metric="营业收入", source=question),))
    assert extract_requirements(question).facts[0].metric == "营业总收入"
    assert extract_requirements(question, extractor=lambda *_: raw).facts[0].metric == "营业总收入"


@pytest.mark.parametrize("quote,valid", [
    ("2024 年度营业收入为人民币 17,089,915.23 万元", True),
    ("2024年度营业收入发生额为人民币17,089,915.23万元", True),
    ("2024年营业总收入为人民币17,089,915.23万元", False),
    ("2023 年营业收入为人民币17,089,915.23万元", False),
])
def test_real_report_amount_formats(quote, valid):
    from reportweave.application.verification.evidence import _supports
    from reportweave.domain.answers import Fact

    fact = Fact(id="f1", metric="营业收入", year=2024, unit="万元", value="17089915.23",
                citation=dict(chunk_id="c", document_version_id="doc", pdf_page=56, quote=quote))
    assert _supports(fact) == valid


def test_repair_explains_extra_field_without_echoing_input():
    from types import SimpleNamespace
    from reportweave.application.verification.verifier import Review
    from reportweave.domain.requirements import TaskRequirements

    review = Review(TaskRequirements(original_question="收入"), ReportScope("idx", ()), Mock())
    result = review(SimpleNamespace(answer='{"text":"回复","stock_code":"private-value"}'))
    assert result.status == "repair" and "stock_code" in result.issues[0].message
    assert "private-value" not in result.issues[0].message

def test_optional_llama_fusion_keeps_scope_and_fails_closed(service):
    pytest.importorskip("llama_index.core")
    from reportweave.rag.online.retrieval.llama_fusion import llama_rrf

    candidate = replace(service, fuse=llama_rrf)
    assert run(candidate) == run(service)
    service.reranker.rerank.reset_mock()
    with pytest.raises(KeyError):
        run(replace(candidate, vectors=Mock(search=Mock(return_value=[VectorHit("foreign", 1.)]))))
    service.reranker.rerank.assert_not_called()


def test_workbench_config_isolation(service):
    from reportweave.rag.core.configuration import Retrieval
    from reportweave.rag.online.pipeline import configure

    fast = configure(service, Retrieval(mode="bm25", rerank=False, expand_neighbors=False))
    assert [c.chunk_id for c in run(fast)] == ["z"]
    assert not service.embedder.mock_calls
    service.reranker.rerank.assert_not_called()
    dense = configure(replace(service, fts=Mock(search=Mock(side_effect=AssertionError))),
                      Retrieval(mode="dense"))
    assert run(dense)
    assert service.mode == "hybrid" and service.reranker is not None


def test_workbench_preview(tmp_path):
    from hashlib import sha256
    from types import SimpleNamespace
    import pymupdf
    from reportweave.rag.core.configuration import Slicing
    from reportweave.rag.offline.pipeline import preview

    path = tmp_path / "test.pdf"
    with pymupdf.open() as pdf:
        for label in ("First page", "Second page"):
            pdf.new_page().insert_text((100, 200), label)
        pdf.save(path)
    doc = SimpleNamespace(archive_path=path, version_id="doc",
                          sha256=sha256(path.read_bytes()).hexdigest())
    result = preview(doc, 2, Slicing())
    assert result["pages"] == 2 and "Second page" in str(result["samples"])
    assert "First page" not in str(result["samples"])
    with pytest.raises(ValueError):
        preview(doc, 3, Slicing())
    path.write_bytes(b"changed")
    with pytest.raises(ValueError):
        preview(doc, 1, Slicing())


def test_trial_both_indexes_and_cleanup(service):
    import os
    import psycopg
    from threading import Lock
    import pymupdf
    from reportweave.application.rag.experiment import Experiment, prepare, compare
    from reportweave.infrastructure.database.settings import DatabaseSettings

    if os.getenv("RW_TRIAL_TEST") != "1":
        pytest.skip("需要隔离双扩展库")
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((100, 200), "Revenue increased")
        data = pdf.tobytes()
    plan = Experiment(identity=dict(stock_code="000858", report_year=2024, report_type="annual_report_full"),
                      queries=["Revenue", "increased"], modes=["bm25", "dense", "hybrid"])
    sample, artifact = prepare(data, plan)
    assert sample["count"] == 1
    service.embedder.dimension = 2
    params = DatabaseSettings.load().url().translate_connect_args(username="user", database="dbname")
    with psycopg.connect(**params, autocommit=True) as conn:
        def tables():
            return conn.execute("SELECT relname FROM pg_class WHERE relname LIKE 'rw_trial_%'").fetchall()

        before = tables()
        for index in ("exact", "hnsw"):
            plan.index = index
            result = compare(service, artifact, plan, conn, Lock(), lambda: None)
            assert len(result["rows"]) == 6
            assert all(row["hits"][0]["pages"] == [1] for row in result["rows"])
            assert tables() == before
        with pytest.raises(PermissionError):
            compare(service, artifact, plan, conn, Lock(), Mock(side_effect=PermissionError))
        assert tables() == before


def test_legacy_snapshot_digest():
    from reportweave.domain.pipelines import PipelineSnapshot
    import json

    current = PipelineSnapshot(name="legacy")
    legacy = current.model_dump(mode="json")
    for key in ("clean", "detect_tables", "parser", "docling_ocr", "strip_headers", "normalize_tables", "link_tables", "vector_index"):
        del legacy["slicing"][key]
    assert current.digest() == sha256(json.dumps(legacy, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert PipelineSnapshot(name="legacy", slicing={"clean": False}).digest() != current.digest()


def test_activation_rejects_stale_or_partial(tmp_path, monkeypatch, service):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from reportweave.interfaces import runtime

    monkeypatch.setattr(runtime, "load_settings", lambda *a: SimpleNamespace(output_directory=tmp_path))
    item = next(iter(service.reader.inputs.values()))
    part = dict(strategy={"key": "test"}, backend={"key": "test"}, location="test", record_count=item.chunk_count)
    def save(key, doc):
        folder = tmp_path / key
        folder.mkdir()
        manifest = IndexManifest(index_version_id=key, built_at="2026-01-01T00:00:00Z",
                                 inputs=[item.model_copy(update={"document_version_id": doc})],
                                 lexical=part, vector=part)
        (folder / "manifest.json").write_text(manifest.model_dump_json())
        return manifest

    save("old", "doc")
    save("new", "doc")
    save("partial", "foreign")
    pointer = tmp_path / "active.txt"
    pointer.write_text("old")
    store = Mock()
    store.count_records.return_value = item.chunk_count
    view = replace(service, vectors=store, fts=store)
    monkeypatch.setattr(runtime, "search_runtime", lambda key: nullcontext((view, runtime.read_manifest(tmp_path, key))))
    with pytest.raises(ValueError):
        runtime.activate_index("partial", "old", Mock())
    assert pointer.read_text() == "old"
    runtime.activate_index("new", "old", Mock())
    assert pointer.read_text().strip() == "new"
    pointer.write_text("old")
    with pytest.raises(ValueError):
        runtime.activate_index("old", "new", Mock())
    assert not (tmp_path / ".activate.lock").exists()


def test_candidate_cache_scope_version_policy_and_fresh_window(service):
    from reportweave.rag.online.resources import ReadScope, RankingCache, reading
    cache = RankingCache()
    engine = replace(service,cache=cache)
    verify = Mock()
    user = ReadScope("alice",frozenset({"doc"}),verify)
    with reading(user):
        first = run(engine,limit=1)
        second = run(engine,query="  营收 ",limit=2)
        assert len(first)==1 and len(second)==2 and first[0]==second[0]
        assert service.reranker.rerank.call_count==1 and verify.call_count==2
        # 命中也必须回到原授权域，不能用先前的成功替代当前的权限检查。
        verify.side_effect = PermissionError
        with pytest.raises(PermissionError):
            run(engine)
        verify.side_effect = None
        with pytest.raises(ValueError):
            run(engine,index_version_id="new")
        with pytest.raises(PermissionError):
            run(engine,document_version_id="other")
        run(replace(engine,aliases=False))
        run(replace(engine,settings=engine.settings.model_copy(update={"rrf_k":30})))
        run(replace(engine,observe_ranks=Mock()))
    with reading(replace(user,caller="bob")):
        run(engine)
    with reading(replace(user,versions=frozenset({"doc","other"}))):
        run(engine)
    run(engine)  # 未绑定问答身份的工作台或 CLI 不共享
    assert service.reranker.rerank.call_count==7
    assert len(cache.entries)==5 and "营业收入" not in repr(cache.entries)


def test_degraded_and_denied_results_do_not_fill_cache(service):
    from reportweave.rag.online.resources import ReadScope, RankingCache, reading
    cache = RankingCache()
    engine = replace(service,cache=cache)
    user = ReadScope("u",frozenset({"doc"}),Mock())
    with reading(user):
        broken = Mock(search=Mock(side_effect=TimeoutError))
        assert isinstance(guarded_query(replace(engine,vectors=broken)),PartialSearch)
        assert not cache.entries
        user.verify.side_effect = PermissionError
        with pytest.raises(PermissionError):
            run(engine)
        assert not cache.entries and not cache.inflight
        user.verify.side_effect = None
        assert len(run(engine))==2 and len(cache.entries)==1


def test_cache_does_not_store_final_financial_selection(service):
    from reportweave.rag.online.resources import ReadScope, RankingCache, reading
    engine = replace(service,cache=RankingCache(),facts=Mock())
    scope = ReportScope("idx",(ScopedReport("000858",2024,"doc"),))
    financial = Mock(scope=scope)
    financial.combine.side_effect = lambda facts,doc,version,results,limit,fits: results[-1:]
    with reading(ReadScope("u",frozenset({"doc"}),Mock())):
        plain = run(engine)
        assert run(engine,financial=financial)==plain[-1:]
        assert run(engine)==plain
    assert service.reranker.rerank.call_count==1 and financial.combine.call_count==1


def test_pg_wait_outside_gpu_slot(service):
    from threading import Lock
    from reportweave.rag.online.resources import Serialized
    gpu = Lock()
    embed = service.embedder.embed
    vector_search = service.vectors.search
    rank = service.reranker.rerank
    phases=[]
    def encode(texts):
        phases.append(("encode",gpu.locked()))
        return embed(texts)
    def retrieve(*args,**kwargs):
        phases.append(("sql",gpu.locked()))
        return vector_search(*args,**kwargs)
    def rerank(query,items):
        phases.append(("rank",gpu.locked()))
        return rank(query,items)
    engine=replace(service,gpu=gpu,vectors=Mock(search=retrieve),reranker=Mock(rerank=rerank),
                   embedder=Serialized(Mock(embed=encode),gpu,service.checkpoint))
    assert run(engine)
    assert phases==[("encode",True),("sql",False),("rank",True)] and not gpu.locked()


def test_cache_key_isolated_when_loaded_model_changes(service):
    from reportweave.rag.online.resources import ReadScope, RankingCache, reading
    engine=replace(service,cache=RankingCache())
    with reading(ReadScope("u",frozenset({"doc"}),Mock())):
        assert run(engine)[0].chunk_id=="a"
        new=Mock()
        new.rerank.return_value=[9.,0.]
        assert run(replace(engine,reranker=new))[0].chunk_id=="z"
        assert run(engine)[0].chunk_id=="a"
    assert new.rerank.call_count==service.reranker.rerank.call_count==1
