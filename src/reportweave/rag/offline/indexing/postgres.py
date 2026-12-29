"""在同一事务创建全文、向量与财务事实索引，逐块与逐项校验后输出版本清单。"""
from datetime import UTC, datetime
from uuid import uuid4

from psycopg import sql

from reportweave.domain.indexes import IndexArtifact, IndexManifest, IndexStrategy
from reportweave.infrastructure.pgsearch_store import PgSearchStore
from reportweave.infrastructure.pgfact_store import PgFactStore
from reportweave.infrastructure.pgvector_store import PgVectorStore
from reportweave.rag.offline.indexing.index_builder import (
    IndexBuildResult, _load_inputs, _build_vectors, _publish_manifest, lexical_records,
)


def build_postgres(input_paths, *, connection, document_store, tokenizer, embedder, output_directory,
                   lexical_strategy, embedding_strategy, write_batch_size=64, job_id=None, stage=None, checkpoint=None, hnsw=True):
    if not connection.autocommit or connection.info.transaction_status != 0 or write_batch_size<1:
        raise ValueError("需要空闲的独立构建连接和有效的批次大小")
    inputs,artifacts,expected = _load_inputs(input_paths,document_store)
    version = (job_id or uuid4()).hex
    name = "reportweave_"+version
    vectors = PgVectorStore(connection,name,dimension=embedder.dimension)
    lexical = PgSearchStore(connection,name)
    count = len(expected)
    manifest = IndexManifest(index_version_id=version,built_at=datetime.now(UTC),inputs=inputs,
        lexical=IndexArtifact(strategy=lexical_strategy,backend=IndexStrategy(key="pg_search",
            parameters={"ranking":"bm25","tokenizer":"whitespace"}),location=name+"_lex",record_count=count),
        vector=IndexArtifact(strategy=embedding_strategy,backend=IndexStrategy(key="pgvector",
            parameters={"distance":"cosine","index":"hnsw" if hnsw else "exact"}),location=name,record_count=count))
    path = output_directory.resolve()/version/"manifest.json"
    path.parent.mkdir(parents=True, exist_ok=job_id is not None)
    if path.exists() or path.parent.resolve().parent != output_directory.resolve():
        raise ValueError("版本已存在或目录无效")
    with connection.transaction():
        populate(connection, vectors, lexical, artifacts, expected, embedder, tokenizer, write_batch_size,
                 checkpoint=checkpoint, hnsw=hnsw)
        if checkpoint:
            checkpoint()
        manifest.facts = PgFactStore(connection, name).build(artifacts)
        if stage is not None:
            stage(connection, manifest)
    # 事务提交后才允许服务发现清单；不改当前活动版本。
    _publish_manifest(path,manifest)
    return IndexBuildResult(path,manifest)


def populate(connection, vectors, lexical, artifacts, expected, embedder, tokenizer,
             write_batch_size=64, *, hnsw=True, checkpoint=None):
    """复用事务内建索引及一致性验证，提交或回滚交给调用方。"""
    vectors.initialize()
    for artifact in artifacts:
        _build_vectors(artifact, embedder, vectors, write_batch_size, checkpoint=checkpoint)
    if checkpoint:
        checkpoint()
    if hnsw:
        vectors.build_hnsw()
    lexical.build(row for artifact in artifacts for row in lexical_records(artifact,tokenizer))
    keys = connection.execute(sql.SQL("""SELECT chunk_id FROM {} JOIN {}
        USING(chunk_id,stock_code,report_year,document_version_id,usage)""").format(
            vectors.table,lexical.table))
    if {r[0] for r in keys}!=expected:
        raise ValueError("两路索引缺失或过滤元数据不一致")
