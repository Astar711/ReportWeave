"""两路召回共享文档范围，原始排名由各自引擎决定。"""

from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Protocol

from reportweave.observability import tracing as obs
from reportweave.rag.core.components import Component, registry
from reportweave.infrastructure.fts_store import FtsFilters, FtsHit
from reportweave.infrastructure.vector_store import VectorFilters, VectorHit
from reportweave.rag.offline.indexing.embedding import TextEmbedder
from reportweave.rag.online.contracts import ProcessedQuery, RetrievalHit


class LexicalSearch(Protocol):
    def search(self, tokens: Iterable[str], *, filters: FtsFilters,
               limit: int) -> tuple[FtsHit, ...]: ...


class VectorSearch(Protocol):
    """两种存储都必须在 Top-K 前限定文档范围。"""

    def search(self, query_vector: Sequence[float], *, filters: VectorFilters,
               limit: int) -> tuple[VectorHit, ...]: ...


@obs.observed("rag.hybrid", "RETRIEVER", count=True)
def hybrid_retrieve(query: ProcessedQuery, version: str, *, fts: LexicalSearch, vectors: VectorSearch,
                    embedder: TextEmbedder, limit: int, mode: str = 'hybrid', availability=None) -> tuple[RetrievalHit, ...]:
    """并行保留健康通道的真实排名。只有受控问答允许部分召回。"""

    def lexical():
        hits = obs.observed("rag.bm25", "RETRIEVER", count=True)(fts.search)(
            query.lexical_tokens, filters=FtsFilters(document_version_id=version), limit=limit)
        return tuple(RetrievalHit(h.chunk_id, "bm25", h.score, i) for i,h in enumerate(hits,1))

    def dense():
        with obs.span("rag.embed", "EMBEDDING"):
            vector, = embedder.embed([query.semantic_query])
        hits = obs.observed("rag.dense", "RETRIEVER", count=True)(vectors.search)(
            vector, filters=VectorFilters(document_version_id=version), limit=limit)
        return tuple(RetrievalHit(h.chunk_id, "dense", h.score, i) for i,h in enumerate(hits,1))

    if availability is None:
        return registry.execute("retrieval", mode, lexical, dense)
    hits = registry.execute("retrieval", mode, lambda: availability.run("bm25", lexical),
                            lambda: availability.run("dense", dense))
    availability.check_recall(mode)
    return hits


def parallel(lexical, dense):
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(copy_context().run, lexical)
        result = dense()
        return pending.result() + result


registry.register("retrieval", Component("hybrid", "1", parallel))
registry.register("retrieval", Component("bm25", "1", lambda lexical, dense: lexical()))
registry.register("retrieval", Component("dense", "1", lambda lexical, dense: dense()))
