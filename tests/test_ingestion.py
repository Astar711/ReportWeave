from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
from pathlib import Path

import pymupdf
import pytest
from typer.testing import CliRunner

from reportweave.domain.documents import DocumentVersion, PendingIdentification, ReportType
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.interfaces.cli import app
from reportweave.rag.offline.ingest import report_import as service
from reportweave.rag.offline.ingest.identify import IdentifiedReport, identify_report


def _create_report(path: Path, *pages: str) -> Path:
    with pymupdf.open() as pdf:
        for text in pages:
            pdf.new_page().insert_text((50, 50), text, fontname="china-s")
        pdf.save(path)
    return path


@pytest.mark.parametrize(
    ("filename", "title", "expected_type"),
    [
        ("000858_2023.pdf", "2023 年度报告全文", ReportType.ANNUAL_REPORT_FULL),
        ("任意文件名.pdf", "2023 年年度报告（摘要）", ReportType.ANNUAL_REPORT_SUMMARY),
    ],
)
def test_identifies_report_from_pdf(
    tmp_path: Path, filename: str, title: str, expected_type: ReportType
) -> None:
    path = _create_report(tmp_path / filename, title, "股票代码：000858")

    result = identify_report(path)

    assert isinstance(result, IdentifiedReport)
    assert result.identity.stock_code == "000858"
    assert result.identity.report_year == 2023
    assert result.identity.report_type is expected_type
    assert {item.pdf_page for item in result.identification_evidence} == {1, 2}


def test_identifies_full_report_with_financial_section(tmp_path: Path) -> None:
    path = _create_report(tmp_path / "600519_2023.pdf", "2023 年年度报告\n公司代码：600519", "第十节 财务报告")

    result = identify_report(path)

    assert isinstance(result, IdentifiedReport)
    assert result.identity.report_type is ReportType.ANNUAL_REPORT_FULL
    assert any(item.pdf_page == 2 for item in result.identification_evidence)


def test_keeps_filename_conflict_pending(tmp_path: Path) -> None:
    path = _create_report(tmp_path / "000858_2023.pdf", "2024 年度报告全文\n股票代码：000858")

    result = identify_report(path)

    assert isinstance(result, PendingIdentification)
    assert result.observed_fields["filename_report_year"] == 2023
    assert result.observed_fields["pdf_report_year"] == 2024


def test_filename_does_not_supply_missing_pdf_stock_code(tmp_path: Path) -> None:
    path = _create_report(tmp_path / "000858_2023.pdf", "2023 年度报告全文")

    result = identify_report(path)

    assert isinstance(result, PendingIdentification)
    assert "stock_code" in result.reason
    assert result.observed_fields["filename_stock_code"] == "000858"


def test_keeps_conflicting_pdf_codes_pending(tmp_path: Path) -> None:
    path = _create_report(
        tmp_path / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858", "公司代码：600519"
    )

    result = identify_report(path)

    assert isinstance(result, PendingIdentification)
    assert result.observed_fields["pdf_stock_code"] == "000858、600519"


def test_does_not_treat_announcement_as_annual_report(tmp_path: Path) -> None:
    path = _create_report(
        tmp_path / "000858_2023.pdf", "关于披露2023年度报告的公告\n股票代码：000858"
    )

    result = identify_report(path)

    assert isinstance(result, PendingIdentification)
    assert "report_type" in result.reason


def _register_pdf(store: DocumentStore, path: Path) -> tuple[DocumentVersion, bool]:
    result = identify_report(path)
    assert isinstance(result, IdentifiedReport)
    with path.open("rb") as source:
        digest = file_digest(source, "sha256").hexdigest()
    return store.register_version(
        result.identity,
        source_path=path,
        sha256=digest,
        identification_evidence=result.identification_evidence,
    )


def test_reuses_registered_version_and_archive(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path / "catalog.sqlite3", tmp_path / "objects")
    path = _create_report(tmp_path / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858")

    version, created = _register_pdf(store, path)
    repeated, repeated_created = _register_pdf(store, path)

    assert created and not repeated_created
    assert repeated == version
    assert store.list_versions(version.identity) == [version]
    assert version.archive_path.name == f"{version.sha256}.pdf"
    assert version.archive_path.read_bytes() == path.read_bytes()
    assert list(store.archive_directory.iterdir()) == [version.archive_path]


def test_concurrent_registration_reuses_one_version(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path / "catalog.sqlite3", tmp_path / "objects")
    path = _create_report(tmp_path / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858")

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(_register_pdf, [store] * 4, [path] * 4))

    assert sum(created for _, created in results) == 1
    assert len({version.version_id for version, _ in results}) == 1
    version = results[0][0]
    assert version.archive_path.read_bytes() == path.read_bytes()
    assert list(store.archive_directory.iterdir()) == [version.archive_path]


def test_preserves_old_archive_when_source_changes(tmp_path: Path) -> None:
    database_path = tmp_path / "catalog.sqlite3"
    archive_directory = tmp_path / "objects"
    store = DocumentStore(database_path, archive_directory)
    path = _create_report(tmp_path / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858")
    original_bytes = path.read_bytes()
    first, _ = _register_pdf(store, path)

    _create_report(path, "2023 年度报告全文\n股票代码：000858\n修订版")
    second, created = _register_pdf(store, path)
    reopened = DocumentStore(database_path, archive_directory)

    assert created and second.identity == first.identity and second.version_id != first.version_id
    assert reopened.list_versions(first.identity) == [first, second]
    assert reopened.get_version(first.version_id) == first
    assert first.archive_path.read_bytes() == original_bytes
    assert second.archive_path.read_bytes() == path.read_bytes()


def test_hash_mismatch_leaves_no_registered_version(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path / "catalog.sqlite3", tmp_path / "objects")
    path = _create_report(tmp_path / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858")
    result = identify_report(path)
    assert isinstance(result, IdentifiedReport)

    with pytest.raises(ValueError, match="SHA-256"):
        store.register_version(
            result.identity,
            source_path=path,
            sha256="0" * 64,
            identification_evidence=result.identification_evidence,
        )

    assert store.list_versions(result.identity) == []
    assert list(store.archive_directory.iterdir()) == []


def test_ingest_reports_results_and_reuses_without_reading_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = DocumentStore(tmp_path / "catalog.sqlite3", tmp_path / "objects")
    source = tmp_path / "reports"
    source.mkdir()
    _create_report(source / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858")
    broken = source / "broken.PDF"
    broken.write_bytes(b"not a pdf")
    pending = _create_report(source / "600519_2023.pdf", "2024 年年度报告全文\n公司代码：600519")
    (source / "README.txt").write_text("Ignore this file.", encoding="utf-8")

    first = service.ingest_reports(source, store)

    assert first.counts == {"created": 1, "reused": 0, "pending": 1, "failed": 1}
    assert [result.status for result in first.results] == ["created", "pending", "failed"]
    assert first.results[1].pending is not None
    assert first.results[2].error

    broken.unlink()
    pending.unlink()
    monkeypatch.setattr(service, "identify_report", _unexpected_identification)
    repeated = service.ingest_reports(source, store)

    assert repeated.counts == {"created": 0, "reused": 1, "pending": 0, "failed": 0}
    assert repeated.results[0].version == first.results[0].version


def _unexpected_identification(*args: object, **kwargs: object) -> None:
    pytest.fail("已有版本不应再次识别 PDF 正文")


def test_known_pdf_renamed_to_conflicting_year_stays_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = DocumentStore(tmp_path / "catalog.sqlite3", tmp_path / "objects")
    source = tmp_path / "reports"
    source.mkdir()
    path = _create_report(source / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858")
    first = service.ingest_reports(source, store)
    path.rename(source / "000858_2024.pdf")
    monkeypatch.setattr(service, "identify_report", _unexpected_identification)

    repeated = service.ingest_reports(source, store)

    pending = repeated.results[0].pending
    assert repeated.counts["pending"] == 1 and pending is not None
    assert pending.observed_fields["filename_report_year"] == 2024
    assert pending.observed_fields["pdf_report_year"] == 2023
    assert first.results[0].version is not None
    assert store.list_versions(first.results[0].version.identity) == [first.results[0].version]


def test_ingest_changed_file_registers_new_version(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path / "catalog.sqlite3", tmp_path / "objects")
    source = tmp_path / "reports"
    source.mkdir()
    path = _create_report(source / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858")
    original_bytes = path.read_bytes()
    first = service.ingest_reports(source, store).results[0]
    _create_report(path, "2023 年度报告全文\n股票代码：000858\n修订版")

    updated = service.ingest_reports(source, store).results[0]

    assert first.version is not None and updated.version is not None
    assert updated.status == "created" and updated.version.version_id != first.version.version_id
    assert store.list_versions(first.version.identity) == [first.version, updated.version]
    assert first.version.archive_path.read_bytes() == original_bytes


def test_ingest_rebuilds_missing_archive_without_reading_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = DocumentStore(tmp_path / "catalog.sqlite3", tmp_path / "objects")
    source = tmp_path / "reports"
    source.mkdir()
    path = _create_report(source / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858")
    first = service.ingest_reports(source, store).results[0]
    assert first.version is not None
    first.version.archive_path.unlink()
    monkeypatch.setattr(service, "identify_report", _unexpected_identification)

    repeated = service.ingest_reports(source, store).results[0]

    assert repeated.status == "reused" and repeated.version == first.version
    assert first.version.archive_path.read_bytes() == path.read_bytes()


def test_ingest_detects_source_change_after_hashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = DocumentStore(tmp_path / "catalog.sqlite3", tmp_path / "objects")
    source = tmp_path / "reports"
    source.mkdir()
    _create_report(source / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858")
    calculate_sha256 = service._calculate_sha256

    def hash_before_replacement(path: Path) -> str:
        digest = calculate_sha256(path)
        _create_report(path, "2023 年度报告全文\n股票代码：000858\n修订版")
        return digest

    monkeypatch.setattr(service, "_calculate_sha256", hash_before_replacement)

    result = service.ingest_reports(source, store).results[0]

    assert result.status == "failed" and result.error is not None
    assert "源文件内容在接入期间发生变化" in result.error
    assert list(store.archive_directory.iterdir()) == []


def _create_cli_config(root: Path) -> Path:
    config_path = root / "configs" / "ingest.toml"
    config_path.parent.mkdir()
    config_path.write_text(
        '[source]\ndirectory = "reports"\n'
        '[storage]\ndatabase = "output/catalog.sqlite3"\narchive_directory = "output/objects"\n',
        encoding="utf-8",
    )
    return config_path


def test_ingest_cli_reads_config_paths_from_project_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    config = _create_cli_config(tmp_path)
    source = tmp_path / "reports"
    source.mkdir()
    _create_report(source / "000858_2023.pdf", "2023 年度报告全文\n股票代码：000858")
    runner = CliRunner()

    first = runner.invoke(app, ["ingest", "--config", str(config)])
    repeated = runner.invoke(app, ["ingest"])

    assert first.exit_code == repeated.exit_code == 0
    assert "新增 1 | 复用 0 | 待核实 0 | 失败 0" in first.stdout
    assert "新增 0 | 复用 1 | 待核实 0 | 失败 0" in repeated.stdout
    assert (tmp_path / "output" / "catalog.sqlite3").is_file()


def test_ingest_cli_reports_pending_and_failed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    config = _create_cli_config(tmp_path)
    source = tmp_path / "reports"
    source.mkdir()
    _create_report(source / "000858_2024.pdf", "2023 年度报告全文\n股票代码：000858")

    pending_only = CliRunner().invoke(app, ["ingest", "--config", str(config)])
    (source / "broken.pdf").write_bytes(b"not a pdf")
    with_failure = CliRunner().invoke(app, ["ingest", "--config", str(config)])

    assert pending_only.exit_code == 0
    assert with_failure.exit_code == 1
    assert "文件名与 PDF 的 report_year 不一致" in with_failure.stdout
    assert "broken.pdf" in with_failure.stdout
    assert "新增 0 | 复用 0 | 待核实 1 | 失败 1" in with_failure.stdout


def test_ingest_cli_rejects_invalid_config(tmp_path: Path) -> None:
    config = tmp_path / "invalid.toml"
    config.write_text("[source]\ndirectory = 123\n", encoding="utf-8")

    result = CliRunner().invoke(app, ["ingest", "--config", str(config)])

    assert result.exit_code == 1
    assert "source.directory" in result.stderr
