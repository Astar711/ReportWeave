"""正式归档、私有实验记录及全局索引操作。"""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import defer
from fastapi.encoders import jsonable_encoder

from reportweave.domain.access import AccessDenied, Permission
from reportweave.domain.documents import ReportType
from reportweave.infrastructure.database.models.pipelines import Build, Snapshot, ExperimentRecord
from reportweave.infrastructure.database.repositories.knowledge_bases import KnowledgeBaseRepository
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.infrastructure.settings import IndexSettings, load_settings
from reportweave.rag.core.components import sidecar
from reportweave.rag.offline.ingest.identify import identify_report, IdentifiedReport
from .builds import authorized_documents
from .experiment import prepare
from .retirement import retire


def ingest(w, token, library, data, plan):
    """仅允许已识别的全文；旧版本复用必须先有原件阅读权。"""
    if plan._export:
        with w.access.db.sessions() as session:
            w.access.require_permission(session, token, Permission.ASSIGN)
    if not data.startswith(b"%PDF-"):
        raise ValueError("请上传 PDF")
    digest = sha256(data).hexdigest()
    with TemporaryDirectory() as folder:
        path = Path(folder) / "report.pdf"
        path.write_bytes(data)
        identified = identify_report(path)
        if (not isinstance(identified, IdentifiedReport) or identified.identity != plan.identity
                or identified.identity.report_type != ReportType.ANNUAL_REPORT_FULL):
            raise ValueError("身份无法确认")
        prepare(data, plan)
        source = w.reports.documents
        store = DocumentStore(source.database_path, source.archive_directory)
        with w.access.management(token, Permission.DOCUMENT, library, "rag.ingest") as (session, actor):
            authorized_documents(w.access, session, actor, library)
            scope = w.access._scope(session, actor)
            existing = store.find_versions_by_sha256(digest)
            if any(d.version_id not in scope.document_version_ids for d in existing):
                raise AccessDenied()
            if any(d.sha256 != digest for d in store.list_versions(plan.identity)):
                raise ValueError("已有同年度不同原件")
            if plan._export and Permission.ASSIGN not in scope.permissions:
                raise AccessDenied()
            if plan.slicing.parser == "mineru" and not plan._export:
                raise ValueError("缺少导出")
            doc, created = store.register_version(identified.identity, source_path=path,
                sha256=digest, identification_evidence=identified.identification_evidence)
            if plan._export:
                target = sidecar(doc)
                target.parent.mkdir(exist_ok=True)
                if target.exists():
                    if target.read_bytes() != plan._export:
                        raise ValueError("已有其他导出")
                else:
                    with target.open("xb") as handle:
                        handle.write(plan._export)
            KnowledgeBaseRepository(session).ensure_document(library, doc.version_id, actor)
            return dict(document=doc.version_id, created=created)


def record(w, token, library, kind, plan, result, documents):
    with w.access.db.sessions.begin() as session:
        actor = w.access.require_permission(session, token, Permission.DOCUMENT)
        if not set(documents) <= authorized_documents(w.access, session, actor, library):
            raise AccessDenied()
        session.add(ExperimentRecord(library_id=library, owner=actor, kind=kind,
            documents=documents, version=w.reports.manifest().index_version_id,
            payload=jsonable_encoder(dict(plan=plan, result=result))))


def history(w, token, library, key=None, delete=False):
    with w.access.db.sessions.begin() as session:
        actor = w.access.require_permission(session, token, Permission.DOCUMENT)
        allowed = authorized_documents(w.access, session, actor, library)
        q = select(ExperimentRecord).filter_by(library_id=library, owner=actor)
        if key is None:
            rows = session.scalars(q.options(defer(ExperimentRecord.payload))
                                   .order_by(ExperimentRecord.created_at.desc()))
            return [dict(id=r.id, created=r.created_at, version=r.version, kind=r.kind)
                    for r in rows if set(r.documents) <= allowed]
        row = session.scalar(q.filter_by(id=key))
        if row is None or not set(row.documents) <= allowed:
            raise LookupError("没有可用记录")
        if delete:
            session.delete(row)
            return {"deleted": True}
        return row.payload


def lifecycle(w, token, library, action=None):
    """管理全局启动指针需要同时拥有系统管理与资料管理权限。"""
    from reportweave.interfaces.runtime import activate_index, read_manifest
    settings = load_settings(None, "index", IndexSettings, {})
    root = settings.output_directory
    with w.access.db.sessions() as session:
        actor = w.access.require_permission(session, token, Permission.ASSIGN)
        authorized_documents(w.access, session, actor, library)
        previous = root / "previous.txt"
        last = previous.read_text("utf8").strip() if previous.exists() else None
        current = read_manifest(root).index_version_id
        if not action:
            return dict(current=current, previous=last)
        if current != action.expected:
            raise ValueError("启动指针发生变化")
        if action.operation == "rollback":
            if not last or action.target != last:
                raise ValueError("回退版本发生变化")
        else:
            key = UUID(action.target)
            job = session.scalar(select(Build).join(Snapshot).where(Build.id == key, Snapshot.library_id == library))
            if not job:
                raise LookupError("未找到任务")
            if action.operation == "activate" and (job.status != "ready" or
                    session.get(Snapshot, job.profile_id).index_version != current):
                raise ValueError("候选版本已过期")
    if action.operation in ("activate", "rollback"):
        activate_index(action.target, current, w.reports.documents)
        return {"restart": True}
    return {"files": retire(w.access.db, settings, key, current, apply=action.operation == "retire")}
