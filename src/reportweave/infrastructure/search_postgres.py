"""独立检索池。关键词和向量在线程内分别借用连接，用完即归还。"""
from contextlib import contextmanager

from psycopg import sql
from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.settings import DatabaseSettings
from reportweave.infrastructure.pgsearch_store import PgSearchStore
from reportweave.infrastructure.pgvector_store import PgVectorStore


class PooledSearch:
    def __init__(self, engine, factory):
        self.engine, self.factory = engine, factory

    def search(self,*args,**kwargs):
        with self.engine.connect() as conn:
            store = self.factory(conn.connection.driver_connection)
            if isinstance(store,PgVectorStore):
                store.db.execute("SET LOCAL hnsw.iterative_scan = strict_order")
            return store.search(*args,**kwargs)

    def count_records(self):
        with self.engine.connect() as conn:
            store = self.factory(conn.connection.driver_connection)
            return store.db.execute(sql.SQL("SELECT count(*) FROM {}").format(store.table)).fetchone()[0]

    def validate_collection(self):
        with self.engine.connect() as conn:
            store = self.factory(conn.connection.driver_connection)
            info = store.db.execute("""SELECT format_type(atttypid,atttypmod)
                FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attname='embedding'""",
                (store.table.as_string(store.db),)).fetchone()
            if not info or info[0]!=f"vector({store.dimension})":
                raise ValueError("向量索引维度不匹配")


@contextmanager
def postgres_search(name,dimension):
    pool = Database(DatabaseSettings.load())
    try:
        # 专用会话跨请求持有读锁，避免服务尚未重启时旧版本被回收。
        import psycopg
        params = pool.engine.url.translate_connect_args(username="user", database="dbname")
        with psycopg.connect(**params, autocommit=True) as lease:
            lease.execute("SELECT pg_advisory_lock_shared(hashtextextended(%s, 0))", (name,))
            yield (PooledSearch(pool.engine, lambda c: PgSearchStore(c, name)),
                   PooledSearch(pool.engine, lambda c: PgVectorStore(c, name, dimension=dimension)))
    finally:
        pool.close()
