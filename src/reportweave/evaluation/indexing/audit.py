"""检查已发布索引的覆盖、报告过滤和归档回链。"""

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Literal

import pymupdf
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import ApiException

from reportweave.domain.indexes import IndexManifest
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.infrastructure.fts_store import FtsFilters, FtsStore
from reportweave.infrastructure.vector_store import VectorFilters, VectorStore
from reportweave.rag.offline.chunking.chunk_builder import ChunkArtifact


@dataclass(frozen=True)
class CitationSample:
    """记录已确认存在的归档 PDF 和物理页序。"""

    chunk_id: str
    archive_pdf: str
    pages: tuple[int, ...]


@dataclass
class IndexAuditReport:
    """供命令行展示或写入 JSON 的巡检结果。"""

    index_version_id: str
    input_count: int
    expected_records: int
    lexical_records: int | None = None
    vector_records: int | None = None
    filter_scope_count: int = 0
    citation_samples: list[CitationSample] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """所有巡检步骤通过时返回真。"""
        return not self.issues


def audit_index(
    manifest: IndexManifest, *, archive: DocumentStore, qdrant: QdrantClient,
) -> IndexAuditReport:
    """对照清单只读核验索引和归档证据。"""
    report = IndexAuditReport(
        manifest.index_version_id, len(manifest.inputs), sum(item.chunk_count for item in manifest.inputs)
    )
    scopes: dict[tuple[str, int, str, Literal["evidence", "reference_only"]], set[str]] = defaultdict(set)
    expected_ids: set[str] = set()
    for item in manifest.inputs:
        try:
            data = item.chunk_artifact_path.read_bytes()
            if sha256(data).hexdigest() != item.chunk_artifact_sha256:
                raise ValueError("切分文件哈希与清单不一致")
            artifact = ChunkArtifact.model_validate_json(data)
            if artifact.document_version_id != item.document_version_id or len(artifact.chunks) != item.chunk_count:
                raise ValueError("切分产物的版本或块数与清单不一致")
            version = archive.get_version(item.document_version_id)
            if version is None:
                raise ValueError("归档版本未登记")
            if (artifact.source_sha256 is not None and artifact.source_sha256 != version.sha256) or (
                artifact.report_identity is not None and artifact.report_identity != version.identity
            ):
                raise ValueError("切分产物的 PDF 哈希或报告身份与归档不一致")
            archive.verify_archive(version)
            with pymupdf.open(version.archive_path) as pdf:
                for kind in ("text", "table"):
                    sample = next((chunk for chunk in artifact.chunks if chunk.kind == kind), None)
                    if sample is None:
                        continue
                    pages = tuple(sorted({source.pdf_page for source in sample.sources}))
                    if any(not 1 <= page <= pdf.page_count for page in pages):
                        raise ValueError(f"证据块 {sample.chunk_id} 的原文页码超出 PDF 范围")
                    report.citation_samples.append(CitationSample(sample.chunk_id, str(version.archive_path), pages))
            for chunk in artifact.chunks:
                if chunk.document_version_id != version.version_id or chunk.chunk_id in expected_ids:
                    raise ValueError(f"块 {chunk.chunk_id} 的版本不一致或 ID 重复")
                expected_ids.add(chunk.chunk_id)
                key = (version.identity.stock_code, version.identity.report_year, version.version_id, chunk.usage)
                scopes[key].add(chunk.chunk_id)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            report.issues.append(f"{item.chunk_artifact_path}：{error}")

    # 输入不可完整复核时，避免把无法确认的块误报为索引多写。
    if report.issues:
        return report

    fts = FtsStore(Path(manifest.lexical.location), read_only=True)
    try:
        report.lexical_records = fts.count_records()
        _check_ids(report, "关键词索引", expected_ids, fts.list_chunk_ids(), report.lexical_records)
        for scope, ids in scopes.items():
            _check_ids(report, f"关键词过滤 {scope}", ids, fts.list_chunk_ids(filters=FtsFilters(*scope)))
    except (OSError, ValueError, sqlite3.Error) as error:
        report.issues.append(f"关键词索引检查失败：{error}")

    try:
        dimension = manifest.vector.strategy.parameters.get("dimension")
        if not isinstance(dimension, int) or isinstance(dimension, bool) or dimension < 1:
            raise ValueError("清单缺少有效的向量维度")
        vector = VectorStore(qdrant, manifest.vector.location, dimension=dimension)
        vector.validate_collection()
        report.vector_records = vector.count_records()
        _check_ids(report, "向量索引", expected_ids, vector.list_chunk_ids(), report.vector_records)
        for scope, ids in scopes.items():
            _check_ids(report, f"向量过滤 {scope}", ids, vector.list_chunk_ids(filters=VectorFilters(*scope)))
    except (OSError, ValueError, ApiException) as error:
        report.issues.append(f"向量索引检查失败：{error}")

    report.filter_scope_count = len(scopes)
    return report


def _check_ids(
    report: IndexAuditReport, label: str, expected: set[str], actual: tuple[str, ...], count: int | None = None,
) -> None:
    """比较记录数和 ID 集合，发现漏写、错写或重复项。"""
    actual_ids = set(actual)
    if len(actual) != len(expected) or actual_ids != expected or (count is not None and count != len(expected)):
        duplicates = len(actual) - len(actual_ids)
        report.issues.append(
            f"{label}覆盖不一致，期望 {len(expected)} 条，实际 {count if count is not None else len(actual)} 条，"
            f"缺少 {len(expected - actual_ids)} 个 ID，多出 {len(actual_ids - expected)} 个 ID，重复 {duplicates} 条"
        )
