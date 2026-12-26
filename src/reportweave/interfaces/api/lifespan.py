from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from dataclasses import replace
from reportweave.application.rag.workbench import Workbench
from reportweave.rag.online.pipeline import execute

from sqlalchemy import text


from reportweave.application.authorization.access_policy import AccessPolicy
from reportweave.application.identity.authentication import Authentication
from reportweave.application.conversation.turn_execution import SessionCoordinator
from reportweave.application.conversation.turn_workflow import TurnWorkflow
from reportweave.application.conversation.history import ConversationHistory
from reportweave.application.knowledge.library_management import LibraryManagement
from reportweave.application.knowledge.report_reader import ReportReader
from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.settings import DatabaseSettings
from reportweave.infrastructure.deepseek import DeepSeekChat
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.interfaces.runtime import build_chat, check_control, search_runtime


class Services:
    """进程共享无用户状态的服务；测试可注入隔离资源。"""

    def __init__(self, db, documents, manifest, chat_factory, probe, debug_search=None):
        """同一清单同时用于授权、检索和原页。"""
        self.db, self.probe = db, probe
        self.auth, self.access = Authentication(db), AccessPolicy(db)
        self.kb = LibraryManagement(self.access, documents)
        self.reports = ReportReader(self.access, documents, manifest)
        self.conversations = ConversationHistory(db, documents, manifest)
        self.turns = TurnWorkflow(self.conversations, chat_factory)
        self.rag = Workbench(self.access, self.reports, debug_search)

    def ready(self):
        """核对真实迁移版本与本地检索后端。"""
        with self.db.engine.connect() as conn:
            if conn.scalar(text("SELECT version_num FROM alembic_version")) != "0012":
                raise RuntimeError("迁移版本不匹配")
        self.probe()


@contextmanager
def production():
    """每个进程只打开一套模型和检索资源，启动失败也释放连接池。"""
    from reportweave.observability import tracing
    from reportweave.interfaces.cli import _load_config

    config = _load_config(Path("configs/ingest.toml"))
    docs = DocumentStore(config.database_path, config.archive_directory, read_only=True)
    model = DeepSeekChat.from_env()
    db = Database(DatabaseSettings.load())
    tracing.configure()
    coordinator, lock = SessionCoordinator(), Lock()
    try:
        with search_runtime() as (search, manifest):
            def probe():
                """只读检查实际集合和词法索引，不发起付费模型请求。"""
                search.vectors.validate_collection()
                if search.vectors.count_records() != manifest.vector.record_count:
                    raise RuntimeError("向量记录数不一致")
                if search.fts.count_records() != manifest.lexical.record_count:
                    raise RuntimeError("索引记录数不一致")

            def guarded_search(*, profile=None, observe=None, **kwargs):
                """串行使用进程共享的编码、精排与原块缓存。"""
                while not lock.acquire(timeout=0.1):
                    check_control()
                try:
                    check_control()
                    if profile is None:
                        return search(**kwargs)
                    return execute(replace(search, observe_ranks=observe),profile,**kwargs)
                finally:
                    lock.release()

            def deny(caller_id):
                """缺少本次请求的授权解析器时拒绝服务。"""
                raise PermissionError("缺少请求授权")

            def encode_memory(text):
                with lock:
                    return search.embedder.embed([text])[0]

            def factory(store):
                """DeepSeek 客户端含可变调用计数，必须按轮隔离。"""
                client = model.model_copy(update={"calls": []})
                return build_chat(docs, guarded_search, deny, client, None, store, coordinator, memory_encode=encode_memory)

            from reportweave.application.rag.experiment import run_trial
            services = Services(db, docs, lambda: manifest, factory, probe, guarded_search)
            services.rag.trial = lambda data, plan, auth: run_trial(data, plan, search, lock, auth)
            yield services
    finally:
        tracing.shutdown()
        db.close()
