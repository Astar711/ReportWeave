"""独立索引表的 pgvector 适配器。连接由调用方管理，每个工作线程独占。"""
from math import isfinite
from typing import Iterable, Sequence

import psycopg
from psycopg import sql

from reportweave.infrastructure.vector_store import VectorFilters, VectorHit, VectorRecord


class PgVectorStore:
    def __init__(self, connection: psycopg.Connection, collection_name: str, *, dimension: int):
        if not 1 <= dimension <= 2000 or not 1 <= len(collection_name.encode()) <= 63:
            raise ValueError("无效表名或 HNSW 向量维度")
        self.db = connection
        self.table = sql.Identifier(collection_name)
        self.dimension = dimension

    def initialize(self):
        """每次构建使用新表，禁止覆盖已发布的索引。"""
        with self.db.transaction():
            self.db.execute(sql.SQL("""CREATE TABLE {} (
                chunk_id text PRIMARY KEY CHECK (trim(chunk_id) <> ''),
                stock_code text NOT NULL CHECK (stock_code ~ '^[0-9]{{6}}$'),
                report_year int NOT NULL CHECK (report_year BETWEEN 1000 AND 9999),
                document_version_id text NOT NULL CHECK (trim(document_version_id) <> ''),
                usage text NOT NULL CHECK (usage IN ('evidence','reference_only')),
                embedding vector({}) NOT NULL)""").format(self.table, self.dimension))
            self.db.execute(sql.SQL("CREATE INDEX ON {} (document_version_id)").format(self.table))

    def build_hnsw(self):
        self.db.execute(sql.SQL("CREATE INDEX ON {} USING hnsw (embedding vector_cosine_ops)").format(self.table))
        self.db.execute(sql.SQL("ANALYZE {}").format(self.table))

    def _vector(self, values):
        if len(values) != self.dimension or not all(map(isfinite, values)) or not any(values):
            raise ValueError("无效余弦向量")
        return "[" + ",".join(map(str, values)) + "]"

    def write_batch(self, records: Iterable[VectorRecord]):
        with self.db.transaction(), self.db.cursor() as cursor:
            cursor.executemany(sql.SQL("""INSERT INTO {} VALUES (%s,%s,%s,%s,%s,%s::vector)
                ON CONFLICT (chunk_id) DO UPDATE SET
                (stock_code,report_year,document_version_id,usage,embedding) =
                (excluded.stock_code,excluded.report_year,excluded.document_version_id,
                 excluded.usage,excluded.embedding)""").format(self.table),
                ((r.chunk_id, r.stock_code, r.report_year, r.document_version_id, r.usage,
                  self._vector(r.vector)) for r in records))

    def search(self, query_vector: Sequence[float], *, filters: VectorFilters | None = None,
               limit: int = 10, exact: bool = False) -> tuple[VectorHit, ...]:
        """与 Qdrant 相同的过滤契约。exact 加零避免使用近似距离索引。"""
        if limit < 1:
            raise ValueError("limit 必须大于 0")
        args = [self._vector(query_vector)]
        conditions = []
        for key, value in vars(filters or VectorFilters()).items():
            if value is not None:
                conditions.append(sql.SQL("{} = %s").format(sql.Identifier(key)))
                args.append(value)
        statement = sql.SQL("""SELECT * FROM (SELECT chunk_id, embedding <=> %s::vector AS distance
            FROM {} WHERE {}) AS candidates ORDER BY {} LIMIT %s""").format(
                self.table, sql.SQL(" AND ").join(conditions) if conditions else sql.SQL("TRUE"),
                sql.SQL("distance + 0") if exact else sql.SQL("distance"))

        rows = self.db.execute(statement, [*args, limit]).fetchall()
        return tuple(VectorHit(key, 1 - distance) for key, distance in rows)
