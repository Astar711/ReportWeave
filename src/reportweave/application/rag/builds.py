"""管理端仅提交已保存方案，任务不保存登录令牌和用户提供的路径。"""
from sqlalchemy import select
from sqlalchemy.orm import defer

from reportweave.domain.access import AccessDenied, Permission
from reportweave.domain.pipelines import PipelineSnapshot
from reportweave.infrastructure.database.models.pipelines import Build, Snapshot
from reportweave.infrastructure.database.models.users import UserModel
from reportweave.infrastructure.database.repositories.knowledge_bases import KnowledgeBaseRepository


def authorized_documents(access, session, actor, library):
    scope = access._scope(session, actor)
    if (session.get(UserModel, actor).status != "active"
            or not {Permission.DOCUMENT, Permission.READ} <= scope.permissions
            or library not in scope.knowledge_base_ids):
        raise AccessDenied()
    return KnowledgeBaseRepository(session).list_document_version_ids([library])


def checked_plan(access, session, job):
    profile = session.get(Snapshot, job.profile_id)
    ids = authorized_documents(access, session, job.created_by, profile.library_id)
    if not set(job.documents) <= ids:
        raise AccessDenied()
    plan = PipelineSnapshot.model_validate(profile.config)
    if plan.digest() != profile.digest:
        raise ValueError("配置摘要不一致")
    return profile.index_version, plan.slicing


class Builds:
    def __init__(self, access, reports):
        self.access, self.reports = access, reports

    def enqueue(self, token, library, profile_id):
        with self.access.management(token, Permission.DOCUMENT, library, "rag.build") as (session, actor):
            manifest = self.reports.manifest()
            profile = session.get(Snapshot, profile_id)
            if not profile or profile.library_id != library or profile.index_version != manifest.index_version_id:
                raise LookupError("方案不属于当前版本")
            scope = authorized_documents(self.access, session, actor, library)
            documents = sorted(scope)
            if not documents:
                raise ValueError("没有可重建文档")
            pending = session.scalar(select(Build).where(
                Build.profile_id == profile_id, Build.status.in_(("queued", "running", "staged"))))
            if pending:
                if pending.documents != documents:
                    raise ValueError("文档已变化，请先取消旧任务")
                return pending.id.hex
            job = Build(profile_id=profile_id, created_by=actor, documents=documents, status="queued")
            session.add(job)
            session.flush()
            return job.id.hex

    def history(self, token, library):
        with self.access.db.sessions() as session:
            actor = self.access.require_permission(session, token, Permission.DOCUMENT)
            authorized_documents(self.access, session, actor, library)
            query = (select(Build, Snapshot.index_version).options(defer(Build.manifest)).join(Snapshot)
                     .where(Snapshot.library_id == library).order_by(Build.created_at.desc()).limit(50))
            return [dict(version=b.id.hex, base=base, profile=b.profile_id, status=b.status,
                         progress=b.progress, total=len(b.documents), error=b.error, created_at=b.created_at)
                    for b, base in session.execute(query)]

    def cancel(self, token, library, key):
        with self.access.management(token, Permission.DOCUMENT, library, "rag.cancel") as (session, actor):
            authorized_documents(self.access, session, actor, library)
            job = session.scalar(select(Build).join(Snapshot).where(
                Build.id == key, Snapshot.library_id == library).with_for_update(of=Build))
            if not job:
                raise LookupError("任务不存在")
            if job.status not in ("queued", "running"):
                raise ValueError("该任务不能取消")
            job.status = "cancelled"
