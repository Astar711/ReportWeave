"""企业问答入口，授权与持久化提交共用短事务。"""

from reportweave.observability import tracing as obs
from uuid import UUID

from sqlalchemy import func, select

from reportweave.application.answering.reader_text import reader_text
from reportweave.domain.access import AccessDenied, Permission
from reportweave.infrastructure.database.repositories.auth_sessions import AuthSessionRepository
from reportweave.infrastructure.database.repositories.conversations import ConversationRepository
from reportweave.infrastructure.database.repositories.conversation_turns import TurnRepository
from reportweave.infrastructure.database.repositories.auth_sessions import login_key
from reportweave.infrastructure.database.models.conversations import ConversationTurn
from reportweave.application.authorization.access_policy import AccessPolicy
from reportweave.application.knowledge.report_scope import build_report_scope


class ConversationHistory:
    """管理会话、可见历史及结果重放。"""

    def __init__(self, db, documents, manifest):
        """清单必须绑定当前检索器。"""
        self.db, self.documents, self.manifest = db, documents, manifest
        self.access = AccessPolicy(db)

    def require_chat_user(self, s, token):
        """与管理写锁协调，并阻止提交前同一登录被并发撤销。"""
        s.execute(select(func.pg_advisory_xact_lock_shared(730031)))
        if not AuthSessionRepository(s).get_active_session(login_key(token), shared=True):
            from reportweave.domain.auth import AuthenticationError
            raise AuthenticationError("登录已失效")
        return self.access.require_permission(s, token, Permission.CHAT)

    def visible_reports(self, s, owner):
        """用同一事务内的库关系与当前发布清单构建范围。"""
        manifest = self.manifest()
        context = self.access.runtime_context(self.access._scope(s, owner), manifest)
        return build_report_scope(context, manifest, self.documents)

    def create(self, token):
        """对话归属来自登录身份。"""
        with self.db.sessions.begin() as s:
            row = ConversationRepository(s).create(self.require_chat_user(s, token))
            return dict(id=row.id, title=row.title, updated_at=row.updated_at)

    def list(self, token, offset, limit):
        """只展示当前员工的对话元数据。"""
        with self.db.sessions.begin() as s:
            rows = ConversationRepository(s).list(self.require_chat_user(s, token), offset, limit)
            return [dict(id=r.id, title=r.title, updated_at=r.updated_at) for r in rows]

    def list_turns(self, token, key, offset, limit):
        """不向前端暴露已失权或旧索引的历史与结构化附件。"""
        with self.db.sessions.begin() as s:
            owner = self.require_chat_user(s, token)
            rows = TurnRepository(s).recent(owner, key, limit, offset, scope=self.visible_reports(s, owner))
            return [dict(run_id=r.run_id, question=r.question, answer=reader_text(r.answer), created_at=r.created_at,
                         status="pending_review" if r.delivery.get("pending_review") else "completed",
                         conversation_id=key, **r.delivery) for r in rows]

    @obs.observed("history.replay")
    def replay(self, token, key, run_id):
        """幂等重放仍受最新授权和当前索引限制。"""
        with self.db.sessions.begin() as s:
            owner = self.require_chat_user(s, token)
            ConversationRepository(s).owned(owner, key)
            scope = self.visible_reports(s, owner)
            row = s.scalar(select(ConversationTurn).filter_by(conversation_id=key, run_id=run_id))
            if (not row or row.index_version_id != scope.index_version_id
                    or not set(row.document_version_ids) <= {r.document_version_id for r in scope.reports}):
                raise AccessDenied("历史不可用")
            obs.trace.get_current_span().set_attribute("rw.original_run_id", str(row.run_id))
            return dict(run_id=run_id, conversation_id=key, question=row.question, answer=reader_text(row.answer),
                        status="pending_review" if row.delivery.get("pending_review") else "completed",
                        **row.delivery)
