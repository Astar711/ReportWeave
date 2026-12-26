"""仅在显式指定的 pgvector 测试库中建表，事务回滚。"""
import os
from uuid import uuid4

import pytest
import psycopg

from reportweave.infrastructure.pgvector_store import PgVectorStore
from reportweave.infrastructure.vector_store import VectorFilters, VectorRecord


@pytest.mark.parametrize("vector", [(0,0), (1,), (1,float("nan"))])
def test_reject_invalid_vector(vector):
    with pytest.raises(ValueError):
        PgVectorStore(None, "test", dimension=2).search(vector)


@pytest.mark.skipif(not os.getenv("RW_PG_TEST"), reason="需要独立 pgvector 测试库")
def test_pgvector_scopes_and_rollback():
    with psycopg.connect(os.environ["RW_PG_TEST"]) as db, db.transaction(force_rollback=True):
        pg = PgVectorStore(db, "test_" + uuid4().hex, dimension=2)
        pg.initialize()
        a = VectorRecord("a",(1,0),"000001",2023,"a1","evidence")
        b = VectorRecord("b",(0,1),"000002",2024,"b1","reference_only")
        pg.write_batch([a,b])
        pg.write_batch([a])
        pg.build_hnsw()
        assert len(pg.search([1,0])) == 2
        for exact in (True,False):
            for scope in [VectorFilters(stock_code="000002"), VectorFilters(report_year=2024),
                          VectorFilters(document_version_id="b1"), VectorFilters(usage="reference_only")]:
                assert [h.chunk_id for h in pg.search([1,0], filters=scope, exact=exact)] == ["b"]
        assert not pg.search([1,0],filters=VectorFilters(document_version_id="missing"))
        with pytest.raises(ValueError):
            pg.write_batch([VectorRecord("c",(1,1),"000002",2024,"b1","evidence"),
                            VectorRecord("d",(0,0),"000002",2024,"b1","evidence")])
        assert len(pg.search([1,0])) == 2
