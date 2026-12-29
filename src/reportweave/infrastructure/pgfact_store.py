"""按发布版本保存财务披露。表名仅由服务端索引版本派生。"""
from psycopg import sql

from reportweave.domain.finance.ontology import ontology
from reportweave.domain.indexes import IndexArtifact, IndexStrategy
from reportweave.rag.offline.indexing.facts import Observation, digest, observations


class PgFactStore:
    def __init__(self, connection, collection):
        if not collection.strip() or len(collection.encode()) > 54:
            raise ValueError("事实表名无效")
        self.db = connection
        self.name = collection + "_facts"
        self.table = sql.Identifier(self.name)

    def build(self, artifacts):
        """与关键词、向量索引共用外层发布事务。每个金额位置必须能原样读回。"""
        items = [r for a in artifacts for r in observations(a)]
        self.db.execute(sql.SQL("""CREATE TABLE {} (
            document_id text NOT NULL, chunk_id text NOT NULL, fiscal_year int NOT NULL,
            stock_code text NOT NULL, report_year int NOT NULL, basis text NOT NULL,
            metric text NOT NULL, concept text, amount numeric NOT NULL, detail text NOT NULL,
            PRIMARY KEY(document_id,chunk_id,fiscal_year))""").format(self.table))
        with self.db.cursor().copy(sql.SQL("COPY {} FROM STDIN").format(self.table)) as copy:
            for r in items:
                copy.write_row((*r.key, r.stock, r.report_year, r.basis, r.metric, r.concept, r.amount,
                                r.model_dump_json()))
        for field in ("metric", "concept"):
            self.db.execute(sql.SQL("CREATE INDEX ON {} (document_id,{},basis,fiscal_year)").format(
                self.table, sql.Identifier(field)))
        spec = IndexArtifact(strategy=IndexStrategy(key="verified-annual-v1", parameters={
            "ontology": ontology().version, "ontology_sha256": ontology().digest, "sha256": digest(items)}),
            backend=IndexStrategy(key="postgres"), location=self.name, record_count=len(items))
        self.validate(spec)
        return spec

    def _read(self, suffix, params=()):
        rows = self.db.execute(sql.SQL("SELECT * FROM {} ").format(self.table) + suffix, params)
        for row in rows:
            entry = Observation.model_validate_json(row[-1])
            if row[:-1] != (*entry.key, entry.stock, entry.report_year, entry.basis,
                            entry.metric, entry.concept, entry.amount):
                raise ValueError("事实索引的检索字段与原始披露不一致")
            yield entry

    def validate(self, spec):
        params = spec.strategy.parameters
        if (spec.location != self.name or spec.backend.key != "postgres" or spec.strategy.key != "verified-annual-v1"
                or params.get("ontology") != ontology().version or params.get("ontology_sha256") != ontology().digest):
            raise ValueError("事实索引版本或本体不一致")
        entries = list(self._read(sql.SQL("")))
        if len(entries) != spec.record_count or digest(entries) != params.get("sha256"):
            raise ValueError("财务事实覆盖或摘要不一致")

    def lookup(self, *, document, fiscal_year, basis, metric, concept):
        """先限制可见文档，再返回至多两条。第二条只用于发现冲突。"""
        key = "concept" if concept else "metric"
        query = sql.SQL("WHERE document_id=%s AND fiscal_year=%s AND basis=%s AND {}=%s LIMIT 2").format(
            sql.Identifier(key))
        return tuple(self._read(query, (document, fiscal_year, basis, concept or metric)))


class PooledFacts:
    def __init__(self, engine, collection, spec):
        self.engine, self.collection = engine, collection
        with engine.connect() as conn:
            PgFactStore(conn.connection.driver_connection, collection).validate(spec)

    def lookup(self, **kwargs):
        with self.engine.connect() as conn:
            return PgFactStore(conn.connection.driver_connection, self.collection).lookup(**kwargs)
