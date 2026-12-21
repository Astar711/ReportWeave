from hashlib import sha256

import pytest

from reportweave.domain.documents import IdentificationEvidence, ReportIdentity, ReportType
from reportweave.domain.parsed_documents import ParsedDocument, SourceLocation, TextBlock
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.rag.offline.chunking.chunker import ChunkingConfig
from reportweave.rag.offline.chunking.chunk_builder import ChunkArtifact, chunk_file, resolve_chunk_source
from reportweave.rag.offline.chunking.table import split_whole_table
from reportweave.rag.offline.chunking.text import split_by_section


def test_bind_chunks_to_archive_by_verified_hash(tmp_path):
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"archive fixture")
    store = DocumentStore(tmp_path / "catalog.sqlite3", tmp_path / "archive")
    identity = ReportIdentity(stock_code="000858", report_year=2025, report_type=ReportType.ANNUAL_REPORT_FULL)
    version, _ = store.register_version(identity, source_path=pdf, sha256=sha256(pdf.read_bytes()).hexdigest(),
                                        identification_evidence=(IdentificationEvidence(pdf_page=1, excerpt="报告"),))
    location = SourceLocation(pdf_page=1)
    document = ParsedDocument(
        document_version_id="evaluation-id", source_sha256=version.sha256,
        blocks=(TextBlock(kind="paragraph", text="报告正文", source=location),),
    )
    cleaned, output = tmp_path / "cleaned.json", tmp_path / "chunks.json"
    cleaned.write_text(document.model_dump_json(), encoding="utf-8")
    config = ChunkingConfig(split_by_section, split_whole_table, "section", "whole")
    chunk_file(cleaned, config, output, store=store)
    artifact = ChunkArtifact.model_validate_json(output.read_bytes())
    assert artifact.document_version_id == artifact.chunks[0].document_version_id == version.version_id
    assert artifact.report_identity == identity
    assert resolve_chunk_source(artifact.chunks[0], location, store) == (version.archive_path, location)

    original = output.read_bytes()
    cleaned.write_text(document.model_copy(update={"document_version_id": version.version_id,
                                                    "source_sha256": "0" * 64}).model_dump_json(), encoding="utf-8")
    with pytest.raises(ValueError, match="哈希"):
        chunk_file(cleaned, config, output, store=store)
    assert output.read_bytes() == original
