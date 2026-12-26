"""单独进程消费构建任务。连接级互斥随进程退出释放，未提交的构建可重新执行。"""
from hashlib import sha256
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb
from sqlalchemy import select, update

from reportweave.application.authorization.access_policy import AccessPolicy
from reportweave.domain.indexes import IndexManifest
from reportweave.infrastructure.database.models.pipelines import Build
from reportweave.rag.core.registry import chunking_config
from reportweave.rag.offline.chunking.chunk_builder import make_artifact, _write_chunk_result
from reportweave.rag.offline.chunking.rows import enrich
from reportweave.rag.offline.indexing.index_builder import _publish_manifest
from reportweave.rag.offline.indexing.postgres import build_postgres
from reportweave.rag.offline.indexing.resources import index_resources
from reportweave.rag.core.components import parse, sidecar, registry
from reportweave.rag.offline.pipeline import process_blocks
from .builds import checked_plan


def connect(db):
    params = db.engine.url.translate_connect_args(username="user", database="dbname")
    return psycopg.connect(**params, autocommit=True)


def managed_folder(root, key):
    root = Path(root).resolve()
    folder = root / key.hex
    if folder.resolve() != folder:
        raise ValueError("版本目录不能重定向")
    return folder


class Worker:
    def __init__(self, db, settings, documents, read_manifest):
        self.db, self.settings = db, settings
        self.documents, self.read_manifest = documents, read_manifest
        self.access = AccessPolicy(db)
        self.resources = None

    def check(self, key, progress):
        with self.db.sessions.begin() as session:
            job = session.get(Build, key, with_for_update=True)
            if job.status != "running":
                raise ValueError("构建已取消")
            job.progress = progress
            return checked_plan(self.access, session, job)

    def inputs(self, key, base, selected, slicing):
        """每个候选拥有独立切片，回收旧版本无需追踪跨版本文件引用。"""
        root = self.settings.chunk_directory.resolve()
        folder = managed_folder(root, key)
        folder.mkdir(parents=True, exist_ok=True)
        paths, progress = [], 0
        original = {i.document_version_id: i for i in base.inputs}
        for n, version in enumerate([*original, *sorted(selected - original.keys())]):
            item = original.get(version)
            target = folder / f"{n}.json"
            if target.is_symlink():
                raise ValueError("非法切片路径")
            if version in selected:
                self.check(key, progress)
                doc = self.documents.get_version(version)
                self.documents.verify_archive(doc)
                blocks = parse(doc.archive_path, slicing, sidecar(doc))
                _, chunks = process_blocks(blocks, version, doc.sha256, slicing)
                if not chunks:
                    raise ValueError("文档切片为空")
                chunks = enrich(chunks, doc.archive_path, doc.identity.report_year)
                artifact = make_artifact(version, doc.sha256, chunking_config(slicing), chunks, doc.identity)
                artifact.lineage = dict(parent_index=base.index_version_id, source_sha256=doc.sha256,
                    settings=slicing.model_dump(), components=registry.catalog(),
                    export_sha256=sha256(sidecar(doc).read_bytes()).hexdigest() if slicing.parser=="mineru" else None)
                _write_chunk_result(target, artifact)
                progress += 1
            else:
                source = item.chunk_artifact_path.resolve(strict=True)
                if not source.is_relative_to(root):
                    raise ValueError("切片超出配置目录")
                data = source.read_bytes()
                if sha256(data).hexdigest() != item.chunk_artifact_sha256:
                    raise ValueError("基础切片摘要异常")
                target.write_bytes(data)
            paths.append(target)
        self.check(key, progress)
        return paths

    def build(self, conn, key, selected):
        expected, slicing = self.check(key, 0)
        base = self.read_manifest(self.settings.output_directory)
        if base.index_version_id != expected:
            raise ValueError("基础索引已改变")
        if not (self.settings.output_directory / "active.txt").is_file():
            raise ValueError("多版本构建前需要显式启动指针")
        paths = self.inputs(key, base, selected, slicing)
        if self.resources is None:
            self.resources = index_resources(self.settings, self.documents)

        def stage(connection, manifest):
            if {i.document_version_id for i in manifest.inputs} != selected | {i.document_version_id for i in base.inputs}:
                raise ValueError("候选文档范围异常")
            self.check(key, len(selected))
            if self.read_manifest(self.settings.output_directory) != base:
                raise ValueError("构建期间启动版本已改变")
            updated = connection.execute("""UPDATE rag_builds SET status='staged', manifest=%s
                WHERE id=%s AND status='running'""", (Jsonb(manifest.model_dump(mode="json")), key))
            if updated.rowcount != 1:
                raise ValueError("任务已取消")

        def checkpoint():
            # 同一连接按批读取已提交的取消状态，避免占用第二条长连接。
            status = conn.execute("SELECT status FROM rag_builds WHERE id=%s", (key,)).fetchone()
            if not status or status[0] != "running":
                raise ValueError("任务已取消")

        build_postgres(paths, connection=conn, job_id=key, stage=stage, checkpoint=checkpoint,
                       hnsw=slicing.vector_index == "hnsw", **self.resources)

    def once(self):
        with connect(self.db) as conn:
            if not conn.execute("SELECT pg_try_advisory_lock(hashtext('rw.index.worker'))").fetchone()[0]:
                return None
            with self.db.sessions.begin() as session:
                job = session.scalar(select(Build).where(Build.status.in_(("queued", "running", "staged")))
                                     .order_by(Build.created_at).limit(1).with_for_update())
                if not job:
                    return None
                key, selected, staged = job.id, set(job.documents), job.status == "staged"
                if not staged:
                    job.status = "running"
            try:
                if not staged:
                    self.build(conn, key, selected)
                with self.db.sessions.begin() as session:
                    job = session.get(Build, key, with_for_update=True)
                    manifest = IndexManifest.model_validate(job.manifest)
                    if job.status != "staged" or manifest.index_version_id != key.hex:
                        raise ValueError("错误的待发布版本")
                    path = managed_folder(self.settings.output_directory, key) / "manifest.json"
                    if not path.exists():
                        _publish_manifest(path, manifest)
                    if self.read_manifest(self.settings.output_directory, key.hex) != manifest:
                        raise ValueError("清单校验失败")
                    job.status, job.error = "ready", None
            except Exception as exc:
                with self.db.sessions.begin() as session:
                    if session.get(Build, key).status == "cancelled":
                        return None
                    session.execute(update(Build).where(Build.id == key, Build.status.in_(("running", "staged")))
                                    .values(status="failed", error=type(exc).__name__))
                raise
            return key.hex
