"""按知识库和当前索引版本读取方案，跨库同文档按可见的最后一次发布选取。"""
from sqlalchemy import select, func
from reportweave.domain.pipelines import PipelineSnapshot
from ..models.pipelines import Snapshot, Release
from ..models.knowledge_bases import KnowledgeBaseDocumentModel as Binding
from .knowledge_grants import KnowledgeGrantRepository


def save(session, library, version, config, actor):
    digest = config.digest()
    row = session.scalar(select(Snapshot).filter_by(library_id=library,index_version=version,digest=digest))
    if row is None:
        row = Snapshot(library_id=library,index_version=version,config=config.model_dump(mode="json"),
                       digest=digest,created_by=actor)
        session.add(row)
        session.flush()
    return row.id


def history(session, library, version):
    rows = session.scalars(select(Snapshot).filter_by(library_id=library,index_version=version)
                           .order_by(Snapshot.created_at.desc()))
    releases = session.scalars(select(Release).join(Snapshot).where(
        Snapshot.library_id==library,Snapshot.index_version==version).order_by(Release.id.desc()).limit(100))
    return dict(index_version=version,profiles=[dict(id=r.id,config=PipelineSnapshot.model_validate(r.config).model_dump(),created_at=r.created_at) for r in rows],
                releases=[dict(id=r.id,profile_id=r.profile_id,created_at=r.created_at) for r in releases])


def publish(session, library, version, profile, actor, expected):
    row = session.get(Snapshot,profile)
    if row is None or row.library_id!=library or row.index_version!=version:
        raise LookupError("方案不存在")
    if PipelineSnapshot.model_validate(row.config).digest()!=row.digest:
        raise ValueError("快照不一致")
    latest = session.scalar(select(Release).join(Snapshot).where(
        Snapshot.library_id==library,Snapshot.index_version==version).order_by(Release.id.desc()).limit(1))
    if (latest.id if latest else None)!=expected:
        raise ValueError("已发布版本发生变化")
    if latest and latest.profile_id==profile:
        return latest.id
    release = Release(profile_id=profile,created_by=actor)
    session.add(release)
    session.flush()
    return release.id


def for_turn(session, user, version):
    libraries = KnowledgeGrantRepository(session).libraries(user)
    if not libraries:
        return {}
    latest = (select(func.max(Release.id)).join(Snapshot)
              .where(Snapshot.index_version==version,Snapshot.library_id.in_(libraries))
              .group_by(Snapshot.library_id))
    query = (select(Binding.document_version_id,Snapshot.config)
             .join(Snapshot,Binding.knowledge_base_id==Snapshot.library_id)
             .join(Release,Release.profile_id==Snapshot.id)
             .where(Release.id.in_(latest)).order_by(Release.id))
    cache = {}
    result = {}
    for key, config, digest in session.execute(query.add_columns(Snapshot.digest)):
        if digest not in cache:
            snapshot = PipelineSnapshot.model_validate(config)
            if snapshot.digest() != digest:
                raise ValueError("已发布配置摘要不一致")
            cache[digest] = snapshot.retrieval
        result[key] = cache[digest]
    return result
