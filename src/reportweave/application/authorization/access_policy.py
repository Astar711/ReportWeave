"""对外以登录凭证识别操作者；服务端提供检索器对应的清单。"""

from reportweave.observability import tracing as obs
import logging
from collections.abc import Callable
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import text

from reportweave.agent.runtime.state import RunContext, configured_tool_limit
from reportweave.domain.access import AccessDenied, AccessScope, Permission
from reportweave.domain.indexes import IndexManifest
from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.repositories.role_assignments import RoleAssignmentRepository
from reportweave.infrastructure.database.repositories.knowledge_bases import KnowledgeBaseRepository
from reportweave.infrastructure.database.repositories.users import UserRepository
from reportweave.application.identity.authentication import Authentication

from reportweave.infrastructure.database.repositories.knowledge_grants import KnowledgeGrantRepository
from .knowledge_grants import KnowledgeGrants
from .role_management import RoleManagement

log = logging.getLogger(__name__)


class AccessPolicy:
    """默认拒绝，任何管理写入都在同一短事务内完成鉴权与变更。"""

    def __init__(self, db: Database):
        """只保存共享连接池，不在服务实例中保存当前用户。"""
        self.db = db
        self.roles = RoleManagement(self)
        self.grants = KnowledgeGrants(self)

    @staticmethod
    def require_permission(session, token: str, permission: Permission) -> UUID:
        """从登录记录解析真实操作人，不接受客户端指定身份。"""
        actor = Authentication.authenticate_in(session, token).user_id
        if permission not in RoleAssignmentRepository(session).permissions(actor):
            raise AccessDenied("无此操作权限")
        return actor

    @contextmanager
    def management(self, token: str, permission: Permission, target: object, action: str):
        """低频管理变更串行检查，提交后记录成功，失败不输出凭据。"""
        actor = None
        try:
            with self.db.sessions.begin() as session:
                repo = RoleAssignmentRepository(session)
                repo.serialize_changes()
                actor = Authentication.authenticate_in(session, token).user_id
                if permission not in repo.permissions(actor):
                    raise AccessDenied("无此操作权限")
                yield session, actor
        except Exception:
            log.warning("管理失败 actor=%s action=%s target=%r", actor, action, target)
            raise
        log.info("管理成功 actor=%s action=%s target=%r", actor, action, target)

    def inspect_user(self, token: str, user_id: UUID) -> AccessScope:
        """系统管理员可核对员工授权记录，不通过此入口交付正文。"""
        with self.db.sessions.begin() as s:
            s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            self.require_permission(s, token, Permission.GRANT)
            if not UserRepository(s).get_by_id(user_id):
                raise LookupError("账户不存在")
            return self._scope(s, user_id)

    def get_access_scope(self, token: str, permission: Permission) -> AccessScope:
        """同一快照解析会话、功能和库成员关系，结束后立即归还连接。"""
        with self.db.sessions.begin() as session:
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            user_id = self.require_permission(session, token, permission)
            return self._scope(session, user_id)

    @staticmethod
    def _scope(session, user_id: UUID) -> AccessScope:
        """管理端查看和员工查询共用同一范围计算规则。"""
        repo = RoleAssignmentRepository(session)
        libraries = KnowledgeGrantRepository(session).libraries(user_id)
        versions = KnowledgeBaseRepository(session).list_document_version_ids(libraries)
        return AccessScope(user_id, repo.roles(user_id), repo.permissions(user_id), libraries, versions)

    @obs.observed("access.resolve")
    def resolve_access(self, token: str, manifest: IndexManifest, permission: Permission = Permission.CHAT):
        """只将授权版本交给运行时，具体可用版本由 build_report_scope 解析。"""
        scope = self.get_access_scope(token, permission)
        return self.runtime_context(scope, manifest), manifest

    @staticmethod
    def runtime_context(scope: AccessScope, manifest: IndexManifest) -> RunContext:
        """问答和提交时共用身份、索引与授权版本映射。"""
        return RunContext(caller_id=str(scope.user_id), index_version_id=manifest.index_version_id,
                             allowed_document_version_ids=scope.document_version_ids,
                             max_model_calls=7, max_tool_calls=configured_tool_limit(), timeout_seconds=180)

    def execute_authorized_turn(self, service, token: str, question: str, session_id: str,
             manifest: Callable[[], IndexManifest], **kwargs):
        """排队前绑定身份，出队及每次复核重新查同一登录，禁止回退到演示授权。"""
        identity = Authentication(self.db).authenticate(token)

        def resolve(caller_id: str):
            """请求私有闭包，凭证不会传给模型或写进 RunContext。"""
            context, current = self.resolve_access(token, manifest())
            if context.caller_id != caller_id:
                raise AccessDenied("登录身份已变化")
            from reportweave.agent.runtime.checkpoint import active
            if journal := active.get():
                allowed = frozenset(journal.data["allowed"])
                if not allowed.issubset(context.allowed_document_version_ids):
                    raise AccessDenied("原始资料范围已缩小")
                context = context.model_copy(update={"allowed_document_version_ids": allowed})
            return context, current

        return service.execute_turn(question, caller_id=identity.caller_id, session_id=session_id,
                            request_access=resolve, **kwargs)
