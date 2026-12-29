"""连接队列准入、Agent 执行和受权提交。"""

from reportweave.observability import tracing as obs
from uuid import UUID

from reportweave.infrastructure.database.repositories.conversations import ConversationRepository
from reportweave.infrastructure.database.repositories.job_queue import JobQueueRepository
from reportweave.infrastructure.database.session_store import PostgresSessionStore
from reportweave.infrastructure.database.repositories.pipelines import for_turn
from .turn_persistence import authorized_commit, public_delivery
from reportweave.application.execution.checkpoints import admission, executing


class TurnWorkflow:
    """一次问答使用独立的执行器和存储回调。"""

    def __init__(self, history, chat_factory):
        """历史服务提供当前登录和资料范围。"""
        self.history = history
        self.chat_factory = chat_factory
        self.load_document = None
        self.search_config = None

    @obs.observed("auth.admission")
    def register_job(self, token, key, question, idem, limits, task_id=None):
        """同一事务确定登录身份、会话归属与队列位置。"""
        with self.history.db.sessions.begin() as s:
            user = self.history.require_chat_user(s, token)
            ConversationRepository(s).owned(user, key)
            options = admission(self.history, s, token, user) if task_id else {}
            return JobQueueRepository(s).register(user, key, question, idem, limits, task_id, **options)

    @obs.observed("chat.execute")
    def execute_turn(self, token: str, key: UUID, question: str, *, job=None):
        """出队前检查归属；外部模型运行期间无长事务。"""
        with self.history.db.sessions.begin() as s:
            user = self.history.require_chat_user(s, token)
            ConversationRepository(s).owned(user, key)

            # 每轮只读取一次，避免补查时切换方案。资料读取权限仍按原流程逐次复核。
            profiles = for_turn(s, user, self.history.manifest().index_version_id)

        commit = authorized_commit(self.history, token, user, key, job)
        service = self.chat_factory(PostgresSessionStore(self.history.db, commit))
        if profiles:
            search = service.search_service

            def scoped_search(**kwargs):
                version = kwargs["document_version_id"]
                return search(profile=profiles.get(version), **kwargs)

            scoped_search.parallel_safe = getattr(search, "parallel_safe", False) is True
            service.search_service = scoped_search
        if job:
            service.event_sink = job
        with executing(self, user, token, key, question, job, service, profiles):
            result = self.history.access.execute_authorized_turn(service, token, question, str(key), self.history.manifest,
                                      cancellation=job.control.token if job else None)
        if result.answer is None:
            if result.state.status == "cancelled":
                if job:
                    job.cancel()
                raise TimeoutError("任务已取消")
            if result.state.status == "timed_out":
                raise TimeoutError("运行超时")
            if result.state.status == "budget_exhausted":
                obs.failure("budget_exhausted")
            raise RuntimeError("本轮未能交付")
        data = public_delivery(result.delivery)
        return dict(run_id=result.state.run_id, conversation_id=key, answer=result.answer,
                    status="pending_review" if data.get("pending_review") else "completed", **data)
