"""构建两路索引并发布通过覆盖校验的构建清单。"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from qdrant_client import QdrantClient

from reportweave.domain.indexes import IndexArtifact, IndexInput, IndexManifest, IndexStrategy
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.infrastructure.fts_store import FtsRecord, FtsStore
from reportweave.infrastructure.vector_store import VectorRecord, VectorStore
from reportweave.rag.offline.chunking.chunk_builder import ChunkArtifact
from reportweave.rag.offline.indexing.embedding import TextEmbedder
from reportweave.rag.offline.indexing.lexical import LexicalTokenizer


@dataclass(frozen=True)
class IndexBuildResult:
    """构建成功后可供 CLI 和实验台展示的结果。"""

    manifest_path: Path
    manifest: IndexManifest


def build_indexes(
    input_paths: Iterable[Path],
    *,
    document_store: DocumentStore,
    tokenizer: LexicalTokenizer,
    embedder: TextEmbedder,
    qdrant_client: QdrantClient,
    qdrant_url: str,
    output_directory: Path,
    lexical_strategy: IndexStrategy,
    embedding_strategy: IndexStrategy,
    write_batch_size: int = 64,
) -> IndexBuildResult:
    """从切分产物构建一次独立版本，并返回已发布的清单。"""
    if write_batch_size < 1:
        raise ValueError("write_batch_size 必须大于 0")
    inputs, artifacts, expected_ids = _load_inputs(input_paths, document_store)

    # 每次构建使用独立文件和集合。未通过校验的版本不会发布清单。
    version_id = uuid4().hex
    version_directory = output_directory.resolve() / version_id
    fts = FtsStore(version_directory / "lexical.sqlite3")
    vectors = VectorStore(qdrant_client, f"reportweave_{version_id}", dimension=embedder.dimension)
    fts.initialize()
    vectors.initialize()

    for artifact in artifacts:
        _build_lexical(artifact, tokenizer, fts, write_batch_size)
        _build_vectors(artifact, embedder, vectors, write_batch_size)

    lexical_count = _verify_coverage(expected_ids, fts.list_chunk_ids(), fts.count_records(), "关键词")
    vector_count = _verify_coverage(expected_ids, vectors.list_chunk_ids(), vectors.count_records(), "向量")
    manifest = IndexManifest(
        index_version_id=version_id,
        built_at=datetime.now(UTC),
        inputs=inputs,
        lexical=IndexArtifact(
            strategy=lexical_strategy,
            backend=IndexStrategy(key="sqlite_fts5", parameters={"ranking": "bm25"}),
            location=str(fts.database_path),
            record_count=lexical_count,
        ),
        vector=IndexArtifact(
            strategy=embedding_strategy,
            backend=IndexStrategy(key="qdrant", parameters={"url": qdrant_url, "distance": "cosine"}),
            location=vectors.collection_name,
            record_count=vector_count,
        ),
    )
    path = version_directory / "manifest.json"
    _publish_manifest(path, manifest)
    return IndexBuildResult(path, manifest)


def _load_inputs(
    paths: Iterable[Path], document_store: DocumentStore,
) -> tuple[tuple[IndexInput, ...], tuple[ChunkArtifact, ...], set[str]]:
    """加载输入，并以归档登记记录为准核对报告身份和证据块 ID。"""
    inputs = []
    artifacts = []
    expected_ids: set[str] = set()
    verified_versions = set()
    for path in paths:
        data = path.read_bytes()
        artifact = ChunkArtifact.model_validate_json(data)
        version = document_store.get_version(artifact.document_version_id)
        if version is None:
            raise LookupError(f"切分产物 {path} 引用了未登记的文档版本：{artifact.document_version_id}")
        if artifact.source_sha256 is not None and artifact.source_sha256 != version.sha256:
            raise ValueError(f"切分产物 {path} 的 PDF 哈希与归档版本不一致")
        if artifact.report_identity is not None and artifact.report_identity != version.identity:
            raise ValueError(f"切分产物 {path} 的报告身份与归档版本不一致")
        if version.version_id not in verified_versions:
            document_store.verify_archive(version)
            verified_versions.add(version.version_id)
        if artifact.stats.total_chunks != len(artifact.chunks):
            raise ValueError(f"切分产物 {path} 的块数与统计不一致")
        for chunk in artifact.chunks:
            if chunk.document_version_id != version.version_id:
                raise ValueError(f"证据块 {chunk.chunk_id} 的归档版本与切分产物不一致")
            if chunk.chunk_id in expected_ids:
                raise ValueError(f"存在重复的证据块 ID：{chunk.chunk_id}")
            expected_ids.add(chunk.chunk_id)
        inputs.append(IndexInput(
            document_version_id=version.version_id,
            chunk_artifact_path=path.resolve(),
            chunk_artifact_sha256=sha256(data).hexdigest(),
            chunk_count=len(artifact.chunks),
        ))
        artifacts.append(artifact.model_copy(update={"report_identity": version.identity}))
    if not expected_ids:
        raise ValueError("没有可索引的证据块")
    return tuple(inputs), tuple(artifacts), expected_ids


def _build_lexical(
    artifact: ChunkArtifact, tokenizer: LexicalTokenizer, store: FtsStore, batch_size: int,
) -> None:
    """分批写入 FTS5，保留词频和用于查询的报告字段。"""
    from itertools import batched
    for batch in batched(lexical_records(artifact, tokenizer), batch_size):
        store.write_batch(batch)


def lexical_records(artifact: ChunkArtifact, tokenizer: LexicalTokenizer):
    """两个全文后端共用相同分词、元数据及版本范围。"""
    identity = artifact.report_identity
    assert identity is not None
    for chunk in artifact.chunks:
        yield FtsRecord(chunk.chunk_id, tokenizer.tokenize(chunk.text), identity.stock_code,
                        identity.report_year, chunk.document_version_id, chunk.usage)


def _build_vectors(
    artifact: ChunkArtifact, embedder: TextEmbedder, store: VectorStore, batch_size: int, *, checkpoint=None,
) -> None:
    """对齐编码结果和证据块顺序，再批量写入 Qdrant。"""
    identity = artifact.report_identity
    assert identity is not None  # 输入阶段已补上登记库中的报告身份。
    for start in range(0, len(artifact.chunks), batch_size):
        if checkpoint:
            checkpoint()
        batch = artifact.chunks[start : start + batch_size]
        embeddings = embedder.embed([chunk.text for chunk in batch])
        store.write_batch(
            VectorRecord(
                chunk.chunk_id, embedding, identity.stock_code,
                identity.report_year, chunk.document_version_id, chunk.usage,
            )
            for chunk, embedding in zip(batch, embeddings, strict=True)
        )


def _verify_coverage(expected: set[str], actual: tuple[str, ...], count: int, label: str) -> int:
    """校验总数和具体证据块 ID，防止等量错写。"""
    actual_ids = set(actual)
    if count != len(expected) or len(actual) != len(expected) or actual_ids != expected:
        missing, extra = len(expected - actual_ids), len(actual_ids - expected)
        raise ValueError(f"{label}索引覆盖校验失败：期望 {len(expected)} 条，计数 {count} 条，缺少 {missing} 个 ID，多出 {extra} 个 ID")
    return count


def _publish_manifest(path: Path, manifest: IndexManifest) -> None:
    """从同目录临时文件原子发布清单，避免读到部分内容。"""
    temporary_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary_path = Path(stream.name)
            stream.write(manifest.model_dump_json(indent=2))
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
