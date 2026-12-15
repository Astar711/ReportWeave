"""保存关键词索引，并使用 SQLite FTS5 检索证据块。"""

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class FtsRecord:
    """已分词的证据块及其过滤字段。"""

    chunk_id: str
    tokens: tuple[str, ...]
    stock_code: str
    report_year: int
    document_version_id: str
    usage: Literal["evidence", "reference_only"]


@dataclass(frozen=True)
class FtsFilters:
    """限制命中的报告和证据用途。"""

    stock_code: str | None = None
    report_year: int | None = None
    document_version_id: str | None = None
    usage: Literal["evidence", "reference_only"] | None = None


@dataclass(frozen=True)
class FtsHit:
    """关键词命中结果。FTS5 的 BM25 分数越低，排名越靠前。"""

    chunk_id: str
    score: float


class FtsStore:
    """在一个索引版本的 SQLite 文件内管理全文索引和元数据。"""

    def __init__(self, database_path: Path, *, read_only: bool = False) -> None:
        """设置索引文件位置，首次写入前调用 initialize。"""
        self.database_path = database_path.resolve()
        self._read_only = read_only

    def _connect(self) -> sqlite3.Connection:
        """巡检以 SQLite 只读模式打开文件，缺失时也不会创建。"""
        database = f"{self.database_path.as_uri()}?mode=ro" if self._read_only else self.database_path
        return sqlite3.connect(database, uri=self._read_only)

    def initialize(self) -> None:
        """创建元数据表和 FTS5 虚拟表，可重复调用。"""
        if self._read_only:
            raise ValueError("关键词索引以只读模式打开")
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            try:
                connection.execute("BEGIN")
                connection.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(tokens)")
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS chunk_metadata (
                        id INTEGER PRIMARY KEY,
                        chunk_id TEXT NOT NULL UNIQUE CHECK (length(trim(chunk_id)) > 0),
                        stock_code TEXT NOT NULL CHECK (stock_code GLOB '[0-9][0-9][0-9][0-9][0-9][0-9]'),
                        report_year INTEGER NOT NULL CHECK (report_year BETWEEN 1000 AND 9999),
                        document_version_id TEXT NOT NULL CHECK (length(trim(document_version_id)) > 0),
                        usage TEXT NOT NULL CHECK (usage IN ('evidence', 'reference_only'))
                    )
                    """
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS chunk_report ON chunk_metadata (stock_code, report_year)"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS chunk_version ON chunk_metadata (document_version_id)"
                )
            except sqlite3.OperationalError as error:
                if "no such module: fts5" in str(error).lower():
                    raise RuntimeError("当前 Python 的 SQLite 未启用 FTS5") from error
                raise

    def write_batch(self, records: Iterable[FtsRecord]) -> None:
        """原子写入新块。重复块 ID 或非法字段会使整批回滚。"""
        with closing(self._connect()) as connection, connection:
            for record in records:
                cursor = connection.execute(
                    """
                    INSERT INTO chunk_metadata (chunk_id, stock_code, report_year, document_version_id, usage)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (record.chunk_id, record.stock_code, record.report_year, record.document_version_id, record.usage),
                )
                connection.execute(
                    "INSERT INTO chunk_fts (rowid, tokens) VALUES (?, ?)",
                    (cursor.lastrowid, " ".join(record.tokens)),
                )

    def search(
        self,
        tokens: Iterable[str],
        *,
        filters: FtsFilters | None = None,
        limit: int = 10,
    ) -> tuple[FtsHit, ...]:
        """匹配任一查询词，在限定范围内按 BM25 取 Top-K。"""
        if limit < 1:
            raise ValueError("limit 必须大于 0")
        terms = dict.fromkeys(token for token in tokens if any(char.isalnum() for char in token))
        if not terms:
            return ()
        # 转义 FTS5 自身的查询语法，避免查询词变成运算符。
        expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
        clauses, values = self._scope_conditions(filters)
        predicates = " AND ".join(["chunk_fts MATCH ?", *clauses])

        with closing(self._connect()) as connection:
            rows = connection.execute(
                f"""
                SELECT metadata.chunk_id, bm25(chunk_fts) AS score
                FROM chunk_fts JOIN chunk_metadata AS metadata ON chunk_fts.rowid = metadata.id
                WHERE {predicates}
                ORDER BY score, metadata.chunk_id
                LIMIT ?
                """,
                (expression, *values, limit),
            ).fetchall()
        return tuple(FtsHit(chunk_id, score) for chunk_id, score in rows)

    def list_chunk_ids(self, *, filters: FtsFilters | None = None) -> tuple[str, ...]:
        """列出符合范围且具有全文索引记录的证据块 ID。"""
        clauses, values = self._scope_conditions(filters)
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        with closing(self._connect()) as connection:
            rows = connection.execute(
                f"""
                SELECT metadata.chunk_id
                FROM chunk_fts JOIN chunk_metadata AS metadata ON chunk_fts.rowid = metadata.id
                {where}
                ORDER BY metadata.chunk_id
                """,
                values,
            ).fetchall()
        return tuple(chunk_id for (chunk_id,) in rows)

    def count_records(self) -> int:
        """统计实际写入全文索引的记录数。"""
        with closing(self._connect()) as connection:
            return connection.execute("SELECT COUNT(*) FROM chunk_fts").fetchone()[0]

    @staticmethod
    def _scope_conditions(filters: FtsFilters | None) -> tuple[list[str], list[str | int]]:
        """让关键词查询和巡检复用同一套元数据过滤。"""
        scope = filters or FtsFilters()
        clauses: list[str] = []
        values: list[str | int] = []
        for column, value in (
            ("stock_code", scope.stock_code),
            ("report_year", scope.report_year),
            ("document_version_id", scope.document_version_id),
            ("usage", scope.usage),
        ):
            if value is not None:
                clauses.append(f"metadata.{column} = ?")
                values.append(value)
        return clauses, values
