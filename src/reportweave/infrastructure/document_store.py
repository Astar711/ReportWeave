"""归档 PDF 原件，并在 SQLite 中登记报告版本。"""

import json
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from hashlib import file_digest
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from reportweave.domain.documents import DocumentVersion, IdentificationEvidence, ReportIdentity


class DocumentStore:
    """按报告身份和内容哈希保存、查询已登记的版本。"""

    def __init__(self, database_path: Path, archive_directory: Path, *, read_only: bool = False) -> None:
        """准备 SQLite 数据库和 PDF 归档目录。"""

        self.database_path = database_path.resolve()
        self.archive_directory = archive_directory.resolve()
        self._read_only = read_only
        if not read_only:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
            self.archive_directory.mkdir(parents=True, exist_ok=True)
            self._initialize_schema()

    def register_version(
        self,
        identity: ReportIdentity,
        *,
        source_path: Path,
        sha256: str,
        identification_evidence: tuple[IdentificationEvidence, ...],
    ) -> tuple[DocumentVersion, bool]:
        """归档原件并登记版本，第二个返回值表示是否新增记录。"""

        if self._read_only:
            raise ValueError("归档登记库以只读模式打开")
        version = DocumentVersion(
            version_id=uuid4().hex,
            identity=identity,
            sha256=sha256,
            source_path=source_path.absolute(),
            archive_path=self.archive_directory / f"{sha256}.pdf",
            identification_evidence=identification_evidence,
        )
        parameters = {
            **identity.model_dump(mode="json"),
            "version_id": version.version_id,
            "sha256": version.sha256,
            "source_path": str(version.source_path),
            "archive_path": version.archive_path.name,
            "identification_evidence": json.dumps(
                [item.model_dump(mode="json") for item in version.identification_evidence],
                ensure_ascii=False,
            ),
        }
        with self._connect() as connection:
            # 先取得写锁，避免并发导入在 Windows 上同时发布同一份原件。
            connection.execute("BEGIN IMMEDIATE")
            self._archive_pdf(version)
            cursor = connection.execute(
                """
                INSERT INTO document_versions (
                    version_id, stock_code, report_year, report_type, sha256,
                    source_path, archive_path, identification_evidence
                ) VALUES (
                    :version_id, :stock_code, :report_year, :report_type, :sha256,
                    :source_path, :archive_path, :identification_evidence
                )
                ON CONFLICT (stock_code, report_year, report_type, sha256) DO NOTHING
                """,
                parameters,
            )
            if cursor.rowcount == 1:
                return version, True

            existing = connection.execute(
                """
                SELECT * FROM document_versions
                WHERE stock_code = :stock_code AND report_year = :report_year
                  AND report_type = :report_type AND sha256 = :sha256
                """,
                parameters,
            ).fetchone()
            if existing is None:
                raise RuntimeError("版本已登记，但无法读取对应记录")
            return self._from_row(existing), False

    def get_version(self, version_id: str) -> DocumentVersion | None:
        """按版本 ID 查询报告和归档原件路径。"""

        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM document_versions WHERE version_id = ?", (version_id,)
            ).fetchone()
        return self._from_row(row) if row is not None else None

    def list_versions(self, identity: ReportIdentity) -> list[DocumentVersion]:
        """按登记顺序列出同一报告的历史版本。"""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM document_versions
                WHERE stock_code = :stock_code AND report_year = :report_year
                  AND report_type = :report_type
                ORDER BY registration_order
                """,
                identity.model_dump(mode="json"),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def find_versions_by_sha256(self, sha256: str) -> list[DocumentVersion]:
        """查找内容相同的已登记版本，供接入时复用识别结果。"""

        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM document_versions WHERE sha256 = ? ORDER BY registration_order",
                (sha256,),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def verify_archive(self, version: DocumentVersion) -> None:
        """校验已归档原件的内容，文件缺失或哈希不符时抛出异常。"""

        with version.archive_path.open("rb") as archived:
            if file_digest(archived, "sha256").hexdigest() != version.sha256:
                raise ValueError(f"归档原件的 SHA-256 不一致：{version.archive_path}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """为每次操作管理 SQLite 连接和事务。"""

        database = f"{self.database_path.as_uri()}?mode=ro" if self._read_only else self.database_path
        with closing(sqlite3.connect(database, uri=self._read_only)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                yield connection

    def _initialize_schema(self) -> None:
        """创建版本表，由唯一约束防止重复登记。"""

        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS document_versions (
                    registration_order INTEGER PRIMARY KEY,
                    version_id TEXT NOT NULL UNIQUE,
                    stock_code TEXT NOT NULL,
                    report_year INTEGER NOT NULL,
                    report_type TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    archive_path TEXT NOT NULL,
                    identification_evidence TEXT NOT NULL,
                    UNIQUE (stock_code, report_year, report_type, sha256)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS document_versions_sha256 ON document_versions (sha256)"
            )

    def _archive_pdf(self, version: DocumentVersion) -> None:
        """保存并校验原件，只在复制完成后公布正式归档路径。"""

        if version.archive_path.exists():
            self.verify_archive(version)
            return

        temporary_path: Path | None = None
        try:
            with NamedTemporaryFile(mode="w+b", dir=self.archive_directory, delete=False) as staged:
                temporary_path = Path(staged.name)
                with version.source_path.open("rb") as source:
                    shutil.copyfileobj(source, staged)
                staged.seek(0)
                if file_digest(staged, "sha256").hexdigest() != version.sha256:
                    raise ValueError(f"源文件的 SHA-256 不一致：{version.source_path}")
            temporary_path.replace(version.archive_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _from_row(self, row: sqlite3.Row) -> DocumentVersion:
        """把 SQLite 记录还原为文档版本和可读取的归档路径。"""

        return DocumentVersion(
            version_id=row["version_id"],
            identity=ReportIdentity(
                stock_code=row["stock_code"],
                report_year=row["report_year"],
                report_type=row["report_type"],
            ),
            sha256=row["sha256"],
            source_path=row["source_path"],
            archive_path=self.archive_directory / row["archive_path"],
            identification_evidence=tuple(
                IdentificationEvidence.model_validate(item)
                for item in json.loads(row["identification_evidence"])
            ),
        )
