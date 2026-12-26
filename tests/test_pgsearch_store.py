"""在独立库验证 BM25 的过滤和重建保护。"""
import os
from uuid import uuid4

import psycopg
import pytest

from reportweave.infrastructure.fts_store import FtsFilters, FtsRecord
from reportweave.infrastructure.pgsearch_store import PgSearchStore


def test_pg_search_input():
    with pytest.raises(ValueError):
        PgSearchStore(None, "a"*55)
    store = PgSearchStore(None, "test")
    assert not store.search(["!", ""])
    with pytest.raises(ValueError):
        store.search(["x"], limit=0)


@pytest.mark.skipif(not os.getenv("RW_PG_SEARCH_TEST"), reason="需 pg_search 实验库")
def test_pg_search_filters():
    with psycopg.connect(os.environ["RW_PG_SEARCH_TEST"]) as db, db.transaction(force_rollback=True):
        store = PgSearchStore(db, "test_"+uuid4().hex)
        rows = [FtsRecord("a",("营收","营收"),"000001",2023,"a","evidence"),
                FtsRecord("b",("营收","下降"),"000002",2024,"b","reference_only")]
        store.build(rows)
        for scope in (FtsFilters(stock_code="000002"), FtsFilters(report_year=2024),
                      FtsFilters(document_version_id="b"), FtsFilters(usage="reference_only")):
            hits = store.search(["营收","未命中"], filters=scope, limit=1)
            assert [h.chunk_id for h in hits] == ["b"]
            assert hits[0].score < 0
        assert not store.search(["营收"], filters=FtsFilters(document_version_id="missing"))
        with pytest.raises(psycopg.errors.DuplicateTable):
            store.build(rows)
        assert len(store.search(["营收"])) == 2
