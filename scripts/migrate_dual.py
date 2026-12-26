"""Copy a frozen local index to a new PG version, never modify the startup pointer."""
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
import sqlite3
from uuid import uuid4

import psycopg
from psycopg import sql
from reportweave.infrastructure.vector_store import open_qdrant

from reportweave.domain.indexes import IndexStrategy
from reportweave.infrastructure.database.settings import DatabaseSettings
from reportweave.infrastructure.fts_store import FtsRecord
from reportweave.infrastructure.pgsearch_store import PgSearchStore
from reportweave.infrastructure.pgvector_store import PgVectorStore
from reportweave.infrastructure.vector_store import VectorRecord
from reportweave.interfaces.runtime import read_manifest
from reportweave.rag.offline.indexing.index_builder import _publish_manifest
from reportweave.rag.online.context.chunk_reader import ChunkReader


def migrate():
    root = Path("artifacts/indexes")
    old = read_manifest(root)
    if old.vector.backend.key == "pgvector":
        raise ValueError("already migrated")
    reader = ChunkReader(old, Path("artifacts/chunks"))
    expected = {(c.chunk_id, i.document_version_id, c.usage)
                for i in old.inputs for c in reader.read(i.document_version_id).chunks}
    version = uuid4().hex
    name = "reportweave_" + version
    new = old.model_copy(deep=True, update=dict(index_version_id=version, built_at=datetime.now(UTC)))
    new.vector.location = name
    new.lexical.location = name + "_lex"
    new.vector.backend = IndexStrategy(key="pgvector", parameters=dict(distance="cosine", index="hnsw"))
    new.lexical.backend = IndexStrategy(key="pg_search", parameters=dict(ranking="bm25", tokenizer="whitespace"))
    params = DatabaseSettings.load().url().translate_connect_args(username="user", database="dbname")
    path = root / version / "manifest.json"

    with psycopg.connect(**params, autocommit=True) as db, closing(open_qdrant(url="http://127.0.0.1:6333",timeout=60)) as client:
        if db.execute("SELECT version_num FROM alembic_version").fetchone() != ("0011",):
            raise ValueError("schema")
        vectors = PgVectorStore(db, name, dimension=1024)
        words = PgSearchStore(db, name)
        print("candidate", version, flush=True)
        with db.transaction():
            vectors.initialize()
            offset = None
            total = 0
            while True:
                batch, offset = client.scroll(old.vector.location, limit=256, offset=offset, with_vectors=True)
                vectors.write_batch(VectorRecord(vector=p.vector, **p.payload) for p in batch)
                total += len(batch)
                if offset is None:
                    break
            print("vectors", total, flush=True)
            db.execute("SET LOCAL maintenance_work_mem='256MB'")
            vectors.build_hnsw()
            with closing(sqlite3.connect(Path(old.lexical.location).as_uri()+"?mode=ro",uri=True)) as src:
                rows = src.execute("""SELECT chunk_id,tokens,stock_code,report_year,document_version_id,usage
                    FROM chunk_metadata JOIN chunk_fts ON chunk_metadata.id=chunk_fts.rowid ORDER BY chunk_metadata.id""")
                words.build(FtsRecord(key,tuple(text.split()),*meta) for key,text,*meta in rows)
            found = db.execute(sql.SQL("""SELECT chunk_id,document_version_id,usage FROM {} FULL JOIN {}
                USING(chunk_id,stock_code,report_year,document_version_id,usage)""").format(vectors.table,words.table)).fetchall()
            if len(found)!=total or total!=old.vector.record_count or set(found)!=expected:
                raise ValueError("coverage")
            if db.execute(sql.SQL("SELECT count(*) FROM {}").format(words.table)).fetchone()[0]!=total:
                raise ValueError("lexical count")
        path.parent.mkdir()
        _publish_manifest(path,new)
        print("verified",version,total)


if __name__ == "__main__":
    migrate()
