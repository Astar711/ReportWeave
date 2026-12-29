from contextlib import contextmanager
from os import getenv
from pathlib import Path
from threading import Lock, RLock
from dataclasses import replace
from reportweave.application.rag.workbench import Workbench
from reportweave.rag.online.pipeline import execute
from reportweave.rag.online.resources import RankingCache, Serialized, holding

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
            if conn.scalar(text("SELECT version_num FROM alembic_version")) != "0013":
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

            dispatcher = SearchDispatcher(search, lock)

            def deny(caller_id):
                """缺少本次请求的授权解析器时拒绝服务。"""
                raise PermissionError("缺少请求授权")

            def encode_memory(text):
                with lock:
                    return search.embedder.embed([text])[0]

            def factory(store):
                """DeepSeek 客户端含可变调用计数，必须按轮隔离。"""
                client = model.model_copy(update={"calls": []})
                return build_chat(docs, dispatcher, deny, client, None, store, coordinator, memory_encode=encode_memory)

            from reportweave.application.rag.experiment import run_trial
            services = Services(db, docs, lambda: manifest, factory, probe, dispatcher)
            # 恢复从清单校验原件，不能用进程内的旧 LRU 掩盖原件变化。
            services.turns.load_document = search.reader._read
            services.turns.search_config = search.settings.model_dump(mode="json")
            services.rag.trial = lambda data, plan, auth: run_trial(data, plan, dispatcher.trial, lock, auth)
            yield services
    finally:
        tracing.shutdown()
        db.close()


class SearchDispatcher:
    """仅在双路独立连接池上缩小临界区。工作台调试与问答共用模型许可。"""

    def __init__(self, search, lock):
        from reportweave.infrastructure.search_postgres import PooledSearch
        self.lock = lock
        self.pooled = all(isinstance(x, PooledSearch) for x in (search.fts, search.vectors))
        mode = getenv("RW_SEARCH_LOCK", "gpu")
        if mode not in {"gpu", "pipeline"}:
            raise ValueError("未知的检索锁策略")
        self.fine = self.pooled and mode == "gpu"
        self.cache = RankingCache(int(getenv("RW_RANK_CACHE_SIZE", "0")),
                                  float(getenv("RW_RANK_CACHE_TTL", "60")))
        # 实验代码已持有 lock，不能再让其进入同一把非重入锁。
        self.trial = replace(search, tokenizer=Serialized(search.tokenizer, RLock(), check_control))
        self.serial = replace(self.trial, cache=self.cache)
        self.online = replace(self.serial, gpu=lock, embedder=Serialized(search.embedder, lock, check_control))

    @property
    def parallel_safe(self):
        return self.pooled and self.fine

    def __call__(self, *, profile=None, observe=None, **kwargs):
        def retrieve(search):
            if observe:
                search = replace(search, observe_ranks=observe)
            return search(**kwargs) if profile is None else execute(search, profile, **kwargs)

        check_control()
        if self.fine:
            return retrieve(self.online)
        with holding(self.lock, check_control, "pipeline"):
            return retrieve(self.serial)
