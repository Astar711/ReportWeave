"""工作台操作复用知识库管理权限，预览和检索还需单独的原文授权。"""
from threading import Lock
from time import perf_counter
from .builds import Builds

from reportweave.domain.access import AccessDenied, Permission
from reportweave.infrastructure.database.repositories import pipelines
from reportweave.infrastructure.database.repositories.knowledge_bases import KnowledgeBaseRepository
from reportweave.rag.offline.pipeline import preview


class Workbench:
    def __init__(self, access, reports, debug_search=None):
        self.builds = Builds(access, reports)
        self.trial_lock = Lock()
        self.trial = None
        self.access, self.reports, self.debug_search = access, reports, debug_search

    def _check(self, token, library, document=None):
        with self.access.db.sessions() as session:
            actor = self.access.require_permission(session,token,Permission.DOCUMENT)
            repo = KnowledgeBaseRepository(session)
            repo.require_active(library)
            if document is not None:
                scope = self.access._scope(session,actor)
                if (Permission.READ not in scope.permissions or library not in scope.knowledge_base_ids
                        or document not in repo.list_document_version_ids([library])):
                    raise AccessDenied()
        if document is not None:
            self.reports.get_report_detail(token,document)

    def describe(self,token,library):
        self._check(token,library)
        version = self.reports.manifest().index_version_id
        with self.access.db.sessions() as session:
            data = pipelines.history(session,library,version)
            scope = self.access._scope(session,self.access.require_permission(session,token,Permission.DOCUMENT))
            ids = KnowledgeBaseRepository(session).list_document_version_ids([library])
        data["documents"] = []
        data["can_manage_index"] = Permission.ASSIGN in scope.permissions
        data["bound_count"] = len(ids) if library in scope.knowledge_base_ids else 0
        if Permission.READ in scope.permissions and library in scope.knowledge_base_ids:
            data["documents"] = [r for r in self.reports.list_reports(token) if r.document_version_id in ids]
        return data

    def save(self,token,library,config):
        from reportweave.rag.core.components import registry
        if not registry.catalog()["parser"].get(config.slicing.parser, {}).get("available"):
            raise ValueError("解析组件不可用")
        with self.access.management(token,Permission.DOCUMENT,library,"rag.save") as (session,actor):
            KnowledgeBaseRepository(session).require_active(library)
            return pipelines.save(session,library,self.reports.manifest().index_version_id,config,actor)

    def publish(self,token,library,profile,expected):
        with self.access.management(token,Permission.DOCUMENT,library,"rag.publish") as (session,actor):
            KnowledgeBaseRepository(session).require_active(library)
            return pipelines.publish(session,library,self.reports.manifest().index_version_id,profile,actor,expected)

    def sample(self,token,library,body):
        self._check(token,library,body.document)
        doc = self.reports.documents.get_version(body.document)
        result = preview(doc,body.page,body.slicing)
        self._check(token,library,body.document)
        return result

    def debug(self,token,library,body):
        self._check(token,library,body.document)
        if self.debug_search is None:
            raise RuntimeError("调试服务不可用")
        stages = {}
        def observe(_,items):
            for stage,rows in items.items():
                if any(c.document_version_id!=body.document for c in rows):
                    raise AccessDenied()
                stages[stage] = [dict(id=c.chunk_id,pages=sorted({s.pdf_page for s in c.sources}),
                                      text=c.text[:400],usage=c.usage) for c in rows]
        start = perf_counter()
        self.debug_search(profile=body.retrieval,observe=observe,query=body.query,
                          index_version_id=self.reports.manifest().index_version_id,
                          document_version_id=body.document,limit=body.retrieval.result_limit)
        self._check(token,library,body.document)
        return dict(stages=stages,elapsed_ms=round(1000*(perf_counter()-start),2))

    def authorize_trial(self, token, library):
        with self.access.db.sessions() as session:
            actor = self.access.require_permission(session, token, Permission.DOCUMENT)
            KnowledgeBaseRepository(session).require_active(library)
            scope = self.access._scope(session, actor)
            if Permission.READ not in scope.permissions or library not in scope.knowledge_base_ids:
                raise AccessDenied()

    def experiment(self, token, library, data, plan):
        def authorize():
            self.authorize_trial(token, library)

        authorize()
        if self.trial is None:
            raise RuntimeError("实验服务不可用")
        result = self.trial(data, plan, authorize)
        authorize()
        return result
