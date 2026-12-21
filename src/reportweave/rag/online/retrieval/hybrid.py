"""两路召回共享文档范围，原始排名由各自引擎决定。"""

from reportweave.observability import tracing as obs
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor

from reportweave.infrastructure.fts_store import FtsFilters, FtsStore
from reportweave.infrastructure.vector_store import VectorFilters, VectorStore
from reportweave.rag.offline.indexing.embedding import TextEmbedder
from reportweave.rag.online.contracts import ProcessedQuery, RetrievalHit


@obs.observed("rag.hybrid", "RETRIEVER", count=True)
def hybrid_retrieve(query: ProcessedQuery, version: str, *, fts: FtsStore, vectors: VectorStore,
                    embedder: TextEmbedder, limit: int) -> tuple[RetrievalHit, ...]:
    """SQLite 在独立线程开只读连接，主线程编码并查询 Qdrant。任一路失败向上传播。"""
    with ThreadPoolExecutor(max_workers=1) as pool:
        lexical_search = obs.observed("rag.bm25", "RETRIEVER", count=True)(fts.search)
        lexical = pool.submit(copy_context().run, lexical_search, query.lexical_tokens,
                              filters=FtsFilters(document_version_id=version), limit=limit)
        with obs.span("rag.embed", "EMBEDDING"):
            vector, = embedder.embed([query.semantic_query])
        dense = obs.observed("rag.dense", "RETRIEVER", count=True)(vectors.search)(vector, filters=VectorFilters(document_version_id=version), limit=limit)
        return tuple(RetrievalHit(h.chunk_id, "bm25", h.score, i) for i, h in enumerate(lexical.result(), 1)) + tuple(
            RetrievalHit(h.chunk_id, "dense", h.score, i) for i, h in enumerate(dense, 1)
        )
