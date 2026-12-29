"""一次搜索只访问一个已授权版本，业务规划和最终回答由外层 Agent 负责。"""

from reportweave.observability import tracing as obs
import logging
from collections.abc import Callable, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from time import monotonic

from reportweave.infrastructure.vector_store import open_qdrant

from reportweave.domain.chunks import Chunk
from reportweave.reliability import PartialSearch, allow_partial
from reportweave.rag.online.availability import Availability, channel_circuits
from reportweave.domain.indexes import IndexManifest
from reportweave.infrastructure.fts_store import FtsStore
from reportweave.infrastructure.settings import IndexSettings, OnlineSettings
from reportweave.infrastructure.vector_store import VectorStore
from reportweave.rag.offline.indexing.embedding import BgeM3Embedder, TextEmbedder
from reportweave.rag.offline.indexing.lexical import JiebaTokenizer, LexicalTokenizer
from reportweave.rag.online.context.assembler import assemble_evidence
from reportweave.rag.online.context.chunk_reader import ChunkReader
from reportweave.rag.online.contracts import RankedCandidate, SearchRequest
from reportweave.rag.online.resources import RankingCache, authorized, holding
from reportweave.rag.online.query.processor import process_query
from reportweave.rag.online.retrieval.fusion import reciprocal_rank_fusion
from reportweave.rag.online.retrieval.hybrid import LexicalSearch, VectorSearch, hybrid_retrieve
from reportweave.rag.online.retrieval.reranker import BgeReranker, Reranker, rerank

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReportSearch:
    """可直接注入 TurnExecutor，外部依赖可替换为测试实现。"""

    reader: ChunkReader
    tokenizer: LexicalTokenizer
    embedder: TextEmbedder
    fts: LexicalSearch
    vectors: VectorSearch
    reranker: Reranker | None
    settings: OnlineSettings
    fits: Callable[[Sequence[Chunk]], bool]

    checkpoint: Callable[[], None] = lambda: None
    # 仅离线实验注入观察器，线上不复制候选或上传原文。
    observe_ranks: Callable | None = None
    fuse: Callable = reciprocal_rank_fusion
    mode: str = 'hybrid'
    aliases: bool = True
    facts: object | None = None
    circuits: dict = field(default_factory=channel_circuits, repr=False, compare=False)
    gpu: object | None = field(default=None, repr=False, compare=False)
    cache: RankingCache | None = field(default=None, repr=False, compare=False)

    @obs.observed("rag.search", "RETRIEVER", count=True)
    def __call__(self, *, index_version_id: str, document_version_id: str, query: str,
                 limit: int, financial=None) -> tuple[Chunk, ...] | PartialSearch:
        """校验范围后固定执行召回、融合、精排、组装，失败不伪装成无命中。"""
        start = monotonic()
        request = SearchRequest(index_version_id=index_version_id, document_version_id=document_version_id,
                                query=query, limit=limit)
        if request.index_version_id != self.reader.index_version_id:
            raise ValueError("索引版本不匹配")
        access = authorized.get()
        if access and request.document_version_id not in access.versions:
            raise PermissionError("超出问答资料范围")
        if financial is not None:
            if self.facts is None or financial.scope.index_version_id != self.reader.index_version_id:
                raise ValueError("财务检索与发布版本不一致")
            if not any(r.document_version_id == document_version_id for r in financial.scope.reports):
                raise PermissionError("未授权的财务事实请求")
        self.checkpoint()
        doc = self.reader.read(request.document_version_id)
        processed = process_query(request.query, self.tokenizer, aliases=self.aliases)
        if not any(c.isalnum() for c in processed.normalized_query):
            return ()
        health = Availability(self.circuits) if allow_partial.get() else None

        def produce():
            nonlocal hits, chunks
            hits = hybrid_retrieve(processed, request.document_version_id, fts=self.fts, vectors=self.vectors,
                                   embedder=self.embedder, limit=self.settings.recall_limit, mode=self.mode,
                                   availability=health)
            self.checkpoint()
            fused = obs.observed("rag.fusion", "CHAIN", count=True)(self.fuse)(hits, k=self.settings.rrf_k, limit=self.settings.fusion_limit)
            # 只从本报告的已校验映射回取，绝不按召回 ID 全局查找。
            chunks = tuple(doc.get(item.chunk_id) for item in fused)

            def rank():
                gate = holding(self.gpu, self.checkpoint, "rerank") if self.gpu and self.reranker and chunks else nullcontext()
                with gate:
                    return obs.observed("rag.rerank", "RERANKER", count=True)(rerank)(
                        processed.semantic_query, chunks, fused, self.reranker)

            if health and self.reranker is not None and chunks:
                ranked = health.run("rerank", rank)
                if "rerank" in health.failures:
                    ranked = rerank(processed.semantic_query, chunks, fused, None)
            else:
                ranked = rank()
            self.checkpoint()
            return tuple((item.fusion, item.rerank_score) for item in ranked), not (health and health.failures)

        hits, chunks = None, ()
        if access and self.cache and self.cache.capacity and not self.observe_ranks:
            # 缓存生命周期仅限当前清单与加载的模型。完整策略和双路实际输入共同区分排名。
            key = (access.caller, tuple(sorted(access.versions)), request.index_version_id, request.document_version_id,
                   self.settings.model_dump_json(), self.aliases, self.mode, self.reranker is not None,
                   id(self.fuse), id(self.embedder), id(getattr(self.reranker, "model", self.reranker)),
                   processed.semantic_query, processed.lexical_tokens, bool(health))

            def checked():
                refs, complete = produce()
                if complete:
                    access.verify()
                return refs, complete

            refs = self.cache.get(key, checked, self.checkpoint)
            if hits is None:
                access.verify()
            self.checkpoint()
        else:
            refs, _ = produce()
        # 只复用排名。引用始终从当前版本回取，邻块、字符上限和财务命中按本轮状态重算。
        ranked = tuple(RankedCandidate(doc.get(f.chunk_id), f, score) for f, score in refs)
        scores = [c.rerank_score for c in ranked if c.rerank_score is not None]
        if scores:
            obs.trace.get_current_span().set_attribute("rw.top_scores", [float(x) for x in scores[:10]])
        self.checkpoint()
        result = obs.observed("rag.evidence", "CHAIN", count=True)(assemble_evidence)(ranked, doc, limit=request.limit, expand=self.settings.expand_neighbors,
                                   fits=self.fits)
        if financial is not None:
            result = financial.combine(self.facts, doc, document_version_id, result, limit, self.fits)
        if self.observe_ranks:
            stages = {channel: [doc.get(h.chunk_id) for h in sorted(hits, key=lambda x: x.rank)
                                if h.channel == channel] for channel in ("bm25", "dense")}
            stages["rrf"] = chunks
            if self.reranker is not None and not (health and "rerank" in health.failures):
                stages["rerank"] = [item.chunk for item in ranked]
            self.observe_ranks(request, {**stages, "context": result})
        logger.info("online index=%s recall=%d fused=%d rerank=%s returned=%d elapsed_ms=%.1f",
                    request.index_version_id, len(hits or ()), len(ranked), self.reranker is not None,
                    len(result), (monotonic() - start) * 1000)
        if health and health.failures:
            missing = tuple(sorted(health.failures))
            obs.trace.get_current_span().set_attribute("rw.degraded", missing)
            if state := obs.current.get():
                state.totals["degraded_searches"] = state.totals.get("degraded_searches", 0) + 1
            return PartialSearch(tuple(result), missing)
        return result


@contextmanager
def open_search(manifest: IndexManifest, index: IndexSettings, settings: OnlineSettings, *,
                fits: Callable[[Sequence[Chunk]], bool], use_reranker: bool = True,
                pg_connection=None, pg_lexical_connection=None,
                checkpoint: Callable[[], None] = lambda: None):
    """从受信配置装配本地模型和只读索引，不采纳清单中任意网络地址或模型路径。"""
    root = index.output_directory.resolve(strict=True)
    directory = (root / manifest.index_version_id).resolve(strict=True)
    native_pg = manifest.vector.backend.key == "pgvector"
    if native_pg != (manifest.lexical.backend.key == "pg_search"):
        raise ValueError("索引两路后端不匹配")
    if native_pg:
        if manifest.lexical.location != manifest.vector.location + "_lex":
            raise ValueError("关键词索引版本不匹配")
    else:
        database = (directory / "lexical.sqlite3").resolve(strict=pg_lexical_connection is None)
        if database.parent != directory or database != Path(manifest.lexical.location).resolve():
            raise ValueError("关键词文件位置不匹配")
    params = manifest.vector.strategy.parameters
    dictionary = sha256(index.user_dictionary.read_bytes()).hexdigest() if index.user_dictionary else None
    if (directory.parent != root or directory.name != manifest.index_version_id
            or manifest.vector.location != f"reportweave_{manifest.index_version_id}"
            or manifest.lexical.strategy.key != "jieba" or manifest.vector.strategy.key != "bge-m3"
            or manifest.lexical.strategy.parameters.get("user_dictionary_sha256") != dictionary
            or index.model_directory is None or str(index.model_directory.resolve()) != params.get("model_directory")
            or params.get("dimension") != BgeM3Embedder.dimension or params.get("max_length") != index.max_length
            or params.get("pooling") != "cls" or params.get("normalization") != "l2"):
        raise ValueError("发布清单与本地索引、分词或编码配置不一致")
    reader = ChunkReader(manifest, index.chunk_directory)
    embedder = BgeM3Embedder(index.model_directory, device=index.device,
                             batch_size=index.embedding_batch_size, max_length=index.max_length)
    reranker = BgeReranker(settings.reranker_directory, device=index.device, batch_size=settings.rerank_batch_size,
                           max_length=settings.rerank_max_length) if use_reranker else None
    if native_pg:
        from reportweave.infrastructure.search_postgres import postgres_search
        with postgres_search(manifest.vector.location, embedder.dimension) as (fts, vectors):
            vectors.validate_collection()
            if (vectors.count_records()!=manifest.vector.record_count
                    or fts.count_records()!=manifest.lexical.record_count):
                raise RuntimeError("索引覆盖数不一致")
            from reportweave.infrastructure.pgfact_store import PooledFacts
            facts = PooledFacts(vectors.engine, manifest.vector.location, manifest.facts) if manifest.facts else None
            yield ReportSearch(reader, JiebaTokenizer(index.user_dictionary), embedder,
                               fts, vectors, reranker, settings, fits, checkpoint, facts=facts)
        return
    lexical: LexicalSearch
    if pg_lexical_connection is not None:
        if pg_lexical_connection is pg_connection:
            raise ValueError("并行检索需要两条独立连接")
        from reportweave.infrastructure.pgsearch_store import PgSearchStore
        lexical = PgSearchStore(pg_lexical_connection, manifest.vector.location)
    else:
        lexical = FtsStore(database, read_only=True)
    if pg_connection is not None:
        # 仅受信调用方可注入专用连接。表名固定绑定已校验的索引版本。
        from reportweave.infrastructure.pgvector_store import PgVectorStore
        vectors = PgVectorStore(pg_connection, manifest.vector.location, dimension=embedder.dimension)
        yield ReportSearch(reader, JiebaTokenizer(index.user_dictionary), embedder,
                           lexical, vectors, reranker, settings, fits, checkpoint)
        return
    client = open_qdrant(url=str(index.qdrant_url), timeout=settings.qdrant_timeout)
    try:
        yield ReportSearch(reader, JiebaTokenizer(index.user_dictionary), embedder,
                                  lexical,
                                  VectorStore(client, manifest.vector.location, dimension=embedder.dimension),
                                  reranker, settings, fits, checkpoint)
    finally:
        client.close()
