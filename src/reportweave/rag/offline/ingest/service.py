"""批量发现、识别和登记本地年报。"""

import sqlite3
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path
from typing import Literal

from pymupdf import FileDataError

from reportweave.domain.documents import DocumentVersion, PendingIdentification
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.rag.offline.ingest.identify import check_filename_identity, identify_report


IngestStatus = Literal["created", "reused", "pending", "failed"]


@dataclass(frozen=True)
class FileIngestResult:
    """一份源文件的接入结果及相关版本或异常信息。"""

    source_path: Path
    status: IngestStatus
    version: DocumentVersion | None = None
    pending: PendingIdentification | None = None
    error: str | None = None


@dataclass(frozen=True)
class IngestSummary:
    """保留批次的逐文件结果并汇总各类状态。"""

    results: tuple[FileIngestResult, ...]

    @property
    def counts(self) -> dict[IngestStatus, int]:
        """按状态统计文件数，没有出现的状态计为零。"""

        counts: dict[IngestStatus, int] = {"created": 0, "reused": 0, "pending": 0, "failed": 0}
        for result in self.results:
            counts[result.status] += 1
        return counts


def ingest_reports(source_directory: Path, store: DocumentStore) -> IngestSummary:
    """处理目录中的 PDF，单个文件失败时继续处理其余文件。"""

    results: list[FileIngestResult] = []
    for path in _discover_pdfs(source_directory):
        try:
            results.append(_ingest_one(path, store))
        except (OSError, FileDataError, ValueError, sqlite3.Error) as error:
            results.append(FileIngestResult(path, "failed", error=str(error)))
    return IngestSummary(tuple(results))


def _discover_pdfs(source_directory: Path) -> list[Path]:
    """返回配置目录直属的 PDF，按路径排序。"""

    return sorted(
        path for path in source_directory.iterdir()
        if path.suffix.lower() == ".pdf" and path.is_file()
    )


def _calculate_sha256(pdf_path: Path) -> str:
    """分段读取文件字节，计算用于查重的 SHA-256。"""

    with pdf_path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def _ingest_one(pdf_path: Path, store: DocumentStore) -> FileIngestResult:
    """先查重，必要时解析正文并登记版本。"""

    digest = _calculate_sha256(pdf_path)
    reused = _try_reuse_version(pdf_path, digest, store)
    if reused is not None:
        return reused

    # 用已校验的字节识别正文，避免把变动后的身份写到旧哈希名下。
    pdf_bytes = pdf_path.read_bytes()
    if sha256(pdf_bytes).hexdigest() != digest:
        raise ValueError("源文件内容在接入期间发生变化，请重新导入")
    identified = identify_report(pdf_path, pdf_bytes=pdf_bytes)
    if isinstance(identified, PendingIdentification):
        return FileIngestResult(pdf_path, "pending", pending=identified)

    version, created = store.register_version(
        identified.identity,
        source_path=pdf_path,
        sha256=digest,
        identification_evidence=identified.identification_evidence,
    )
    return FileIngestResult(pdf_path, "created" if created else "reused", version=version)


def _try_reuse_version(
    pdf_path: Path, digest: str, store: DocumentStore
) -> FileIngestResult | None:
    """哈希唯一命中时验证文件名和归档，复用已确认的身份。"""

    versions = store.find_versions_by_sha256(digest)
    if len(versions) != 1:
        return None
    version = versions[0]
    pending = check_filename_identity(pdf_path, version.identity)
    if pending is not None:
        return FileIngestResult(pdf_path, "pending", pending=pending)

    try:
        store.verify_archive(version)
    except FileNotFoundError:
        # 归档缺失时从同哈希的源文件恢复，保留原版本 ID 和识别依据。
        version, _ = store.register_version(
            version.identity,
            source_path=pdf_path,
            sha256=digest,
            identification_evidence=version.identification_evidence,
        )
    return FileIngestResult(pdf_path, "reused", version=version)
