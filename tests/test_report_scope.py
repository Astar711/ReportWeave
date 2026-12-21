from unittest.mock import create_autospec

import pytest

from reportweave.agent.runtime.state import RunContext
from reportweave.domain.report_scope import ReportVersionConflict
from reportweave.application.knowledge.report_scope import build_report_scope
from reportweave.domain.documents import DocumentVersion, ReportType
from reportweave.domain.indexes import IndexManifest
from reportweave.infrastructure.document_store import DocumentStore


def scope_inputs(*allowed):
    context = RunContext(
        caller_id="test", index_version_id="idx", allowed_document_version_ids=allowed,
        max_model_calls=3, max_tool_calls=2, timeout_seconds=10,
    )
    strategy = {"key": "test"}
    artifact = dict(strategy=strategy, backend=strategy, location="test", record_count=3)
    manifest = IndexManifest(
        index_version_id="idx", built_at="2026-01-01T00:00:00Z", lexical=artifact, vector=artifact,
        inputs=[
            dict(document_version_id=key, chunk_artifact_path="chunks", chunk_artifact_sha256="a" * 64,
                 chunk_count=int(key != "empty"))
            for key in ("a", "b", "summary", "empty")
        ],
    )
    store = create_autospec(DocumentStore, instance=True)

    def lookup(key):
        kind = ReportType.ANNUAL_REPORT_SUMMARY if key == "summary" else ReportType.ANNUAL_REPORT_FULL
        return DocumentVersion(
            version_id=key, identity=dict(stock_code="000858", report_year=2024, report_type=kind),
            sha256="a" * 64, source_path="source", archive_path="archive",
            identification_evidence=[dict(pdf_page=1, excerpt="test")],
        )

    store.get_version.side_effect = lookup
    return context, manifest, store


def test_scope_reads_only_authorized_indexed_reports():
    context, manifest, store = scope_inputs("b", "outside", "empty")
    scope = build_report_scope(context, manifest, store)
    store.get_version.assert_called_once_with("b")
    assert scope.resolve("000858", 2024) == "b"
    assert scope.resolve("000858", 2023) is None
    assert scope.resolve("600519", 2024) is None


def test_empty_permissions():
    context, manifest, store = scope_inputs()
    assert build_report_scope(context, manifest, store).reports == ()
    store.get_version.assert_not_called()


def test_summary_cannot_replace_full_report():
    assert build_report_scope(*scope_inputs("summary")).reports == ()


def test_multiple_versions_are_not_silently_merged():
    scope = build_report_scope(*scope_inputs("a", "b"))
    with pytest.raises(ReportVersionConflict):
        scope.resolve("000858", 2024)


def test_wrong_index_rejected_before_lookup():
    context, manifest, store = scope_inputs("a")
    with pytest.raises(ValueError, match="索引清单"):
        build_report_scope(context, manifest.model_copy(update={"index_version_id": "other"}), store)
    store.get_version.assert_not_called()


def test_missing_registration():
    context, manifest, store = scope_inputs("a")
    store.get_version.side_effect = None
    store.get_version.return_value = None
    with pytest.raises(ValueError, match="归档登记"):
        build_report_scope(context, manifest, store)
