"""按索引版本存储 Jieba 词序列，以 pg_search 的 BM25 返回候选。"""
from collections.abc import Iterable

import psycopg
from psycopg import sql

from reportweave.infrastructure.fts_store import FtsFilters, FtsHit, FtsRecord


class PgSearchStore:
    """调用者独占连接，混合检索时与向量路使用不同连接。"""

    def __init__(self, connection: psycopg.Connection, collection_name: str):
        if not collection_name.strip() or len(collection_name.encode()) > 54:
            raise ValueError("索引版本表名无效")
        self.db = connection
        self.table = sql.Identifier(collection_name + "_lex")

    def build(self, records: Iterable[FtsRecord]) -> None:
        """一次性构建，失败回滚，已有版本禁止覆盖。"""
        with self.db.transaction():
            self.db.execute(sql.SQL("""CREATE TABLE {} (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                chunk_id text UNIQUE NOT NULL CHECK(trim(chunk_id) <> ''),
                tokens text NOT NULL, stock_code text NOT NULL CHECK(stock_code ~ '^[0-9]{{6}}$'),
                report_year int NOT NULL CHECK(report_year BETWEEN 1000 AND 9999),
                document_version_id text NOT NULL CHECK(trim(document_version_id) <> ''),
                usage text NOT NULL CHECK(usage IN ('evidence','reference_only')))""").format(self.table))
            statement = sql.SQL("""COPY {} (chunk_id,tokens,stock_code,report_year,
                                  document_version_id,usage) FROM STDIN""").format(self.table)
            with self.db.cursor().copy(statement) as copy:
                for r in records:
                    copy.write_row((r.chunk_id, " ".join(r.tokens), r.stock_code, r.report_year,
                                    r.document_version_id, r.usage))
            self.db.execute(sql.SQL("""CREATE INDEX ON {} USING bm25
                (id, (tokens::pdb.whitespace), (document_version_id::pdb.literal),
                 (stock_code::pdb.literal), report_year, (usage::pdb.literal))
                WITH (key_field='id')""").format(self.table))
            self.db.execute(sql.SQL("ANALYZE {}").format(self.table))

    def search(self, tokens: Iterable[str], *, filters: FtsFilters | None = None,
               limit: int = 10) -> tuple[FtsHit, ...]:
        if limit < 1:
            raise ValueError("limit 必须大于 0")
        terms = dict.fromkeys(t for t in tokens if any(ch.isalnum() for ch in t))
        if not terms:
            return ()
        args = [" ".join(terms)]
        conditions = [sql.SQL("tokens ||| %s")]
        for field, value in vars(filters or FtsFilters()).items():
            if value is not None:
                conditions.append(sql.SQL("{} = %s").format(sql.Identifier(field)))
                args.append(value)
        query = sql.SQL("""SELECT chunk_id,pdb.score(id) AS score FROM {} WHERE {}
                           ORDER BY score DESC,chunk_id LIMIT %s""").format(
            self.table, sql.SQL(" AND ").join(conditions))
        rows = self.db.execute(query, [*args, limit]).fetchall()
        # 与 FtsHit 现有约定一致，负分越低越好。
        return tuple(FtsHit(key, -score) for key, score in rows)
