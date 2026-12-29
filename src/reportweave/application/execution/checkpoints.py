"""只在后台任务生效。检查点内容限本次登录、原始范围、原索引和原会话顺序。"""
from contextlib import contextmanager
from hashlib import sha256
import json

from sqlalchemy import func, select

from reportweave.agent.runtime.checkpoint import CheckpointError, Journal, SCHEMA, active, digest, initial
from reportweave.domain.access import AccessDenied
from reportweave.infrastructure.database.models.conversations import ConversationTurn
from reportweave.infrastructure.database.models.jobs import JobRecord
from reportweave.infrastructure.database.repositories.auth_sessions import AuthSessionRepository, login_key
from reportweave.infrastructure.database.repositories.pipelines import for_turn
from reportweave.observability import tracing as obs
from reportweave.observability.usage import VERSION


def configuration(profiles, allowed):
    return digest({key: value.model_dump(mode="json") for key, value in profiles.items() if key in allowed})


def admission(history, s, token, user):
    login = AuthSessionRepository(s).get_active_session(login_key(token))
    if not login or login.user_id != user:
        raise AccessDenied("原登录不可用")
    manifest = history.manifest()
    versions = history.access._scope(s, user).document_version_ids
    allowed = versions.intersection(x.document_version_id for x in manifest.inputs)
    profiles = configuration(for_turn(s, user, manifest.index_version_id), allowed)
    return dict(login_id=login.id, checkpoint=initial(digest(manifest.model_dump(mode="json")), allowed, profiles))


def watermark(s, key):
    # 正式轮次只追加或整段清空。另由 history 步骤核对实际加载的历史内容。
    return list(s.execute(select(func.count(), func.max(ConversationTurn.id))
                          .where(ConversationTurn.conversation_id == key)).one())


def validate(s, history, user, key, data, profiles=None):
    manifest = history.manifest()
    if data["schema"] != SCHEMA or data["index"] != digest(manifest.model_dump(mode="json")):
        raise CheckpointError()
    versions = history.access._scope(s, user).document_version_ids
    if not set(data["allowed"]).issubset(versions):
        raise AccessDenied("原执行范围失效")
    if profiles is None:
        profiles = for_turn(s, user, manifest.index_version_id)
    if data["profiles"] != configuration(profiles, data["allowed"]):
        raise CheckpointError()
    if "history" in data and watermark(s, key) != data["history"]:
        raise CheckpointError()


def owned(s, job):
    row = s.scalar(select(JobRecord).filter_by(id=job.number, lease=job.lease, attempt=job.attempt,
        status="running").where(JobRecord.expires > func.clock_timestamp()).with_for_update())
    if row is None:
        raise TimeoutError
    if row.cancel_requested:
        job.cancel()
        raise TimeoutError
    job.check()
    return row


@contextmanager
def executing(workflow, user, token, key, question, job, service, profiles):
    if job is None or not job.record:
        yield
        return
    history = workflow.history

    def persist(data, spend):
        if len(json.dumps(data, ensure_ascii=False).encode()) > 2_000_000:
            raise CheckpointError()
        with history.db.sessions.begin() as s:
            if history.require_chat_user(s, token) != user:
                raise AccessDenied("登录身份已变化")
            validate(s, history, user, key, data)
            row = owned(s, job)
            row.checkpoint, row.spend = data, spend

    with history.db.sessions.begin() as s:
        if history.require_chat_user(s, token) != user:
            raise AccessDenied("登录身份已变化")
        login = AuthSessionRepository(s).get_active_session(login_key(token))
        row = owned(s, job)
        if (row.user_id != user or row.conversation_id != key or not login or row.login_id != login.id
                or row.digest != sha256(question.encode()).hexdigest() or not row.checkpoint):
            raise CheckpointError()
        data = row.checkpoint
        validate(s, history, user, key, data, profiles)
        data.setdefault("history", watermark(s, key))
        models = [t for t in data["steps"] if t["kind"].startswith("model.")]
        if any("result" not in t for t in models):
            raise CheckpointError("uncertain_call")
        if (row.spend or {}) != (models[-1]["balance"] if models else {}):
            raise CheckpointError()
        if data["steps"] and getattr(type(service.model), "supports_checkpoints", False) is not True:
            # 接入其他客户端前要先提供发送前预占和确认回执，否则不能证明上次没有送达。
            raise CheckpointError("uncertain_call")

    journal = Journal(data, persist, workflow.load_document)
    model = service.model
    journal.flush_barriers = getattr(type(model), "supports_checkpoints", False) is not True
    # 只记录可比较的执行策略摘要。模型实例、请求头、连接等不进入快照。
    guards = service.policy.model_dump(mode="json")
    if not guards["parallel_reads"]:
        guards.pop("parallel_reads")  # 兼容引入并行开关前保存的顺序执行回执。
    policy = dict(guards=guards, budget=service.budget.model_dump(mode="json"),
                  financial=service.financial_mode, backend=type(model).__name__, price=VERSION,
                  search=workflow.search_config,
                  model={k: getattr(model, k) for k in ("model", "max_tokens", "max_calls", "timeout")
                         if isinstance(getattr(model, k, None), (str, int, float))})
    binding = active.set(journal)
    try:
        journal.barrier("runtime", policy)
        yield
    finally:
        active.reset(binding)
        if state := obs.current.get():
            state.root.set_attributes({"rw.attempt": job.attempt, "rw.reused_steps": journal.reused})
        journal.check()
