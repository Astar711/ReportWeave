"""读取清洗结果，执行切分并保存供索引加载的证据产物。"""

from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, Field

from reportweave.domain.chunks import Chunk
from reportweave.domain.documents import DocumentVersion, ReportIdentity
from reportweave.domain.parsed_documents import ParsedDocument, SourceLocation
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.rag.offline.chunking.chunker import ChunkingConfig, chunk_document


class ChunkingStats(BaseModel):
    """按内容类型和引用用途统计切分结果。"""

    total_chunks: int
    text_chunks: int
    table_chunks: int
    reference_only_chunks: int


class ChunkArtifact(BaseModel):
    """单份文档的切分产物，可由索引阶段读回。"""

    document_version_id: str
    source_sha256: str | None = None
    report_identity: ReportIdentity | None = None
    lineage: dict = Field(default_factory=dict)
    text_strategy_key: str
    table_strategy_key: str
    stats: ChunkingStats
    chunks: tuple[Chunk, ...]


@dataclass(frozen=True)
class ChunkingResult:
    """供命令行或其他调用方展示的运行结果。"""

    output_path: Path
    stats: ChunkingStats


def chunk_file(input_path: Path, config: ChunkingConfig, output_path: Path, *,
               store: DocumentStore | None = None) -> ChunkingResult:
    """切分一份清洗后的 JSON，成功写出后返回产物路径和统计。"""
    document = _read_cleaned_document(input_path)
    if input_path.resolve() == output_path.resolve() or (
        output_path.exists() and input_path.samefile(output_path)
    ):
        raise ValueError("切分产物不能覆盖输入文件")

    version = _resolve_version(document, store) if store is not None else None
    if version is not None:
        document = document.model_copy(update={
            "document_version_id": version.version_id, "source_sha256": version.sha256,
        })
    chunks = chunk_document(document, config)
    if version:
        from reportweave.rag.offline.chunking.rows import enrich
        chunks = enrich(chunks, version.archive_path, version.identity.report_year)
    artifact = make_artifact(document.document_version_id, document.source_sha256, config, chunks, version.identity if version else None)
    _write_chunk_result(output_path, artifact)
    return ChunkingResult(output_path=output_path, stats=artifact.stats)


def make_artifact(version_id, digest, config, chunks, identity) -> ChunkArtifact:
    """归档构建和临时实验共用相同的切片统计及策略标识。"""
    table_count = sum(chunk.kind == "table" for chunk in chunks)
    stats = ChunkingStats(
        total_chunks=len(chunks),
        text_chunks=len(chunks) - table_count,
        table_chunks=table_count,
        reference_only_chunks=sum(chunk.usage == "reference_only" for chunk in chunks),
    )
    return ChunkArtifact(
        document_version_id=version_id,
        source_sha256=digest,
        report_identity=identity,
        text_strategy_key=config.text_strategy_key,
        table_strategy_key=config.table_strategy_key,
        stats=stats,
        chunks=chunks,
    )


def _resolve_version(document: ParsedDocument, store: DocumentStore) -> DocumentVersion:
    """优先使用正式版本 ID，实验产物只能通过 PDF 哈希唯一绑定。"""
    version = store.get_version(document.document_version_id)
    if version is not None:
        if document.source_sha256 is not None and version.sha256 != document.source_sha256:
            raise ValueError("清洗产物的 PDF 哈希与已登记文档版本不一致")
    else:
        if document.source_sha256 is None:
            raise ValueError("文档版本未登记且缺少 PDF 哈希，无法绑定归档")
        matches = store.find_versions_by_sha256(document.source_sha256)
        if len(matches) != 1:
            raise ValueError(f"PDF 哈希匹配到 {len(matches)} 个归档版本，无法唯一绑定")
        version = matches[0]
    store.verify_archive(version)
    return version


def resolve_chunk_source(chunk: Chunk, source: SourceLocation, store: DocumentStore) -> tuple[Path, SourceLocation]:
    """将证据块的指定位置解析为归档 PDF 和物理页坐标。"""
    context = chunk.table.context_sources if chunk.row_evidence and chunk.table else ()
    if source not in chunk.sources and source not in context:
        raise ValueError("指定位置不在证据块的来源列表中")
    version = store.get_version(chunk.document_version_id)
    if version is None:
        raise LookupError(f"未登记的文档版本：{chunk.document_version_id}")
    store.verify_archive(version)
    return version.archive_path, source


def _read_cleaned_document(input_path: Path) -> ParsedDocument:
    """读入并验证清洗产物的数据结构。"""
    return ParsedDocument.model_validate_json(input_path.read_bytes())


def _write_chunk_result(output_path: Path, artifact: ChunkArtifact) -> None:
    """在同目录写完临时文件后再替换目标。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output_path.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(artifact.model_dump_json(indent=2))
        temporary_path.replace(output_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
