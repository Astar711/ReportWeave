"""通过实际 PostgreSQL 检查队列、事务恢复和版本回收。"""
import os
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

import pymupdf
import pytest

from reportweave.application.rag.worker import Worker, connect
from reportweave.application.rag.retirement import retire
from reportweave.domain.access import Role, AccessDenied
from reportweave.domain.documents import ReportIdentity
from reportweave.domain.indexes import IndexStrategy
from reportweave.infrastructure.database.models.pipelines import Build
from reportweave.interfaces.runtime import read_manifest


def queue(web, e):
    url = f"/api/v1/rag/{e.library}"
    with web.client(e.operator) as c:
        profile = c.post(url + "/profiles", json={"name": "trial"}).json()["id"]
        assert c.post(url + "/builds", json={"profile": profile}).status_code == 403
    e.access.roles.set_role(e.admin, e.user, Role.KNOWLEDGE_ADMIN, enabled=True)
    with web.client(e.token) as c:
        def start():
            result = c.post(url + "/builds", json={"profile": profile})
            assert result.status_code == 202
            return result.json()["version"]
        version = start()
        assert start() == version
        assert c.get(url + "/builds").json()[0]["total"] == 1
        assert c.post(f"{url}/builds/{version}/cancel").status_code == 200
        assert c.get(url + "/builds").json()[0]["status"] == "cancelled"
        return UUID(start())


def test_revoked_before_build(web, enterprise, access_db):
    e = enterprise
    key = queue(web, e)
    e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
    with pytest.raises(AccessDenied):
        Worker(access_db, None, e.docs, None).once()
    with access_db.sessions() as session:
        assert session.get(Build, key).status == "failed"


@pytest.mark.skipif(os.getenv("RW_TRIAL_TEST") != "1", reason="需要双扩展测试库")
def test_worker_recover_and_retire(web, enterprise, access_db, tmp_path):
    e = enterprise
    key = queue(web, e)
    settings = SimpleNamespace(output_directory=tmp_path / "indexes", chunk_directory=tmp_path / "chunks")
    root = settings.output_directory
    (root / "idx").mkdir(parents=True)
    (root / "active.txt").write_text("idx")
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((80, 100), "Revenue increased")
        path = tmp_path / "source.pdf"
        pdf.save(path)
    for doc in e.versions.values():
        doc.archive_path = path
        doc.sha256 = sha256(path.read_bytes()).hexdigest()
        doc.identity = ReportIdentity(**vars(doc.identity))
    from reportweave.rag.offline.chunking.chunk_builder import make_artifact
    from reportweave.rag.offline.parsing.parser import PyMuPdfParser
    from reportweave.rag.offline.pipeline import process_blocks
    from reportweave.rag.core.configuration import Slicing
    from reportweave.rag.core.registry import chunking_config

    doc = e.versions["b"]
    _, chunks = process_blocks(PyMuPdfParser().parse(path), "b", doc.sha256, Slicing())
    artifact = make_artifact("b", doc.sha256, chunking_config(Slicing()), chunks, doc.identity)
    original = settings.chunk_directory / "original.json"
    original.parent.mkdir()
    original.write_bytes(artifact.model_dump_json().encode())
    e.manifest.inputs[1].chunk_artifact_path = original
    e.manifest.inputs[1].chunk_artifact_sha256 = sha256(original.read_bytes()).hexdigest()
    (root / "idx" / "manifest.json").write_bytes(e.manifest.model_dump_json().encode())
    with connect(access_db) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.execute("CREATE EXTENSION IF NOT EXISTS pg_search")
    worker = Worker(access_db, settings, e.docs, read_manifest)
    worker.resources = dict(document_store=e.docs, tokenizer=SimpleNamespace(tokenize=str.split),
        embedder=SimpleNamespace(dimension=2, embed=lambda texts: [(1.0, 0.0)] * len(texts)),
        output_directory=root, lexical_strategy=IndexStrategy(key="jieba"),
        embedding_strategy=IndexStrategy(key="bge-m3"))
    with access_db.sessions.begin() as session:
        session.get(Build, key).status = "running"
    if os.getenv("RW_REAL_BUILD_TEST") == "1":
        from reportweave.infrastructure.settings import IndexSettings, load_settings
        with pymupdf.open("data/reports/2023-2025/000333_2023.pdf") as report:
            report.select([159, 160, 161])
            real = tmp_path / "report.pdf"
            report.save(real)
        a = e.versions["a"]
        a.archive_path, a.sha256 = real, sha256(real.read_bytes()).hexdigest()
        a.identity = ReportIdentity(stock_code="000333", report_year=2023, report_type="annual_report_full")
        worker.settings = load_settings(None, "index", IndexSettings, {
            "output_directory": root, "chunk_directory": settings.chunk_directory})
        worker.resources = None
    else:
        def cancel_during_encoding(texts):
            with web.client(e.token) as client:
                url = f"/api/v1/rag/{e.library}/builds/{key.hex}/cancel"
                assert client.post(url).status_code == 200
            return [(1., 0.)] * len(texts)

        encoder = worker.resources["embedder"]
        original_embed = encoder.embed
        encoder.embed = cancel_during_encoding
        assert worker.once() is None
        with connect(access_db) as conn:
            assert conn.execute("SELECT to_regclass(%s)", ("reportweave_" + key.hex,)).fetchone()[0] is None
        assert retire(access_db, settings, key, "idx", apply=True) == 2
        encoder.embed = original_embed
        key = queue(web, e)
    assert worker.once() == key.hex
    manifest = read_manifest(root, key.hex)
    assert read_manifest(root).index_version_id == "idx"
    if os.getenv("RW_REAL_BUILD_TEST") == "1":
        print("Published candidate counts", manifest.vector.record_count, manifest.lexical.record_count)
        assert manifest.vector.record_count > 2
    assert manifest.inputs[1].chunk_artifact_path.read_bytes() == original.read_bytes()
    with access_db.sessions.begin() as session:
        job = session.get(Build, key)
        assert job.status == "ready"
        job.status = "staged"
    (root / key.hex / "manifest.json").unlink()
    assert worker.once() == key.hex
    assert read_manifest(root, key.hex) == manifest
    assert retire(access_db, settings, key, "idx") == 2
    (root / "previous.txt").write_text(key.hex)
    with pytest.raises(ValueError):
        retire(access_db, settings, key, "idx", apply=True)
    (root / "previous.txt").unlink()
    with connect(access_db) as conn:
        conn.execute("SELECT pg_advisory_lock_shared(hashtextextended(%s, 0))", (manifest.vector.location,))
        with pytest.raises(ValueError):
            retire(access_db, settings, key, "idx", apply=True)
    assert retire(access_db, settings, key, "idx", apply=True) == 2
    with connect(access_db) as conn:
        for name in (manifest.vector.location, manifest.lexical.location):
            assert conn.execute("SELECT to_regclass(%s)", (name,)).fetchone()[0] is None
    assert original.exists() and not (root / key.hex).exists()
    assert not (settings.chunk_directory / key.hex).exists()
    with access_db.sessions() as session:
        assert session.get(Build, key).status == "retired"
