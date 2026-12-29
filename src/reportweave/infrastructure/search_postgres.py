"""独立检索池。关键词和向量在线程内分别借用连接，用完即归还。"""
from contextlib import contextmanager
from threading import BoundedSemaphore

from psycopg import sql
from reportweave.agent.runtime.guards import current_control, RunStopped
from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.settings import DatabaseSettings
from reportweave.infrastructure.pgsearch_store import PgSearchStore
from reportweave.infrastructure.pgvector_store import PgVectorStore


class PooledSearch:
    def __init__(self, engine, factory, slots=None):
        self.engine, self.factory = engine, factory
        self.slots = slots

    @contextmanager
    def _checkout(self):
        """两路召回共用限额。等待许可时可取消，SQL 超时只在当前事务生效。"""
        control = current_control.get()

        def remaining():
            if control.token.cancelled():
                raise RunStopped("cancelled", "已取消检索")
            left = control.remaining()
            if left <= 0:
                raise TimeoutError
            return left

        if self.slots is not None:
            if control:
                while not self.slots.acquire(timeout=min(0.1, remaining())):
                    pass
            else:
                self.slots.acquire()
        try:
            if control:
                remaining()
            with self.engine.connect() as conn:
                driver = conn.connection.driver_connection
                if control:
                    driver.execute("SELECT set_config('statement_timeout', %s, true)",
                                   (str(max(1, int(remaining() * 1000))),))
                yield driver
        finally:
            if self.slots is not None:
                self.slots.release()

    def search(self,*args,**kwargs):
        with self._checkout() as driver:
            store = self.factory(driver)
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
    settings = DatabaseSettings.load()
    pool = Database(settings)
    slots = BoundedSemaphore(settings.pool_size)
    try:
        # 专用会话跨请求持有读锁，避免服务尚未重启时旧版本被回收。
        import psycopg
        params = pool.engine.url.translate_connect_args(username="user", database="dbname")
        with psycopg.connect(**params, autocommit=True) as lease:
            lease.execute("SELECT pg_advisory_lock_shared(hashtextextended(%s, 0))", (name,))
            yield (PooledSearch(pool.engine, lambda c: PgSearchStore(c, name), slots),
                   PooledSearch(pool.engine, lambda c: PgVectorStore(c, name, dimension=dimension), slots))
    finally:
        pool.close()
