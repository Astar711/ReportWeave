"""后台任务控制。公开 task_id 始终沿用既有 HTTP 契约。"""

import asyncio

from sqlalchemy import func, select

from reportweave.infrastructure.database.repositories.job_queue import JobQueueRepository
from reportweave.infrastructure.database.repositories.conversations import ConversationRepository


def failure_hint(code):
    """仅向任务所有者提供操作建议，隐藏内部异常、工具名及受限文档。"""
    if code == "budget_exhausted":
        return "本轮执行预算不足，请缩小问题范围后重试。"
    if code == "uncertain_call":
        return "上次请求的结果未确认，已停止自动重发。重新提问可能产生额外用量。"
    if code in {"checkpoint_invalid", "recovery_exhausted"}:
        return "原任务无法安全续跑，请核对资料范围和当前对话后重新提问。"
    if code in {"lease_lost", "circuit_open", "rate_limited", "unavailable"}:
        return "服务暂时繁忙，请稍后重试。"
    if code == "access":
        return "当前登录或资料授权发生变化，请重新登录或联系管理员。"
    if code == "persistence":
        return "回答未能保存，请稍后重试。"
    if code in {"judge_error", "verification_error"}:
        return "核验服务暂时无法完成检查，请稍后重试。"
    if code in {"incomplete", "invalid_review", "invalid_answer", "judge_reject", "judge_repair",
                "amounts_mismatch", "evidence_mismatch", "lineage_mismatch"}:
        return "本次回答未通过核验，暂无法提供可靠结论。"
    if code in {"model_error", "extraction_error", "empty_answer", "connection_error",
                "invalid_response", "provider_config"}:
        return "模型服务暂时无法完成回答，请稍后重试。"
    if code == "retrieval_error":
        return "资料检索暂时不可用，请稍后重试。"
    return "本次问答未完成，请稍后重试。"


class JobControl:
    """统一检查任务所有权，查询和取消分开处理。"""

    def __init__(self, scheduler):
        """复用原调度器的会话权限边界。"""
        self.scheduler = scheduler
        self.history = scheduler.turns.history

    async def submit_job(self, token, key, question, idem):
        """幂等受理后按内部编号返回快照。"""
        job = await self.scheduler.submit(token, key, question, idem, background=True)
        return await asyncio.to_thread(self._lookup, token, JobQueueRepository.get_by_number, job.number)

    def list_summaries(self, token, conversation_ids):
        """侧栏只返回本人任务标识和状态，不查询问答正文。"""
        with self.history.db.sessions.begin() as session:
            owner = self.history.require_chat_user(session, token)
            return JobQueueRepository(session).conversation_summaries(owner, conversation_ids)

    def get_job(self, token, task_id):
        """读取公开任务及其可见结果。"""
        return self._lookup(token, JobQueueRepository.get_by_public_id, task_id)

    def find_latest_job(self, token, conversation_id):
        """优先恢复仍在执行的任务，否则返回最近提交。"""
        with self.history.db.sessions.begin() as session:
            owner = self.history.require_chat_user(session, token)
            ConversationRepository(session).owned(owner, conversation_id)
            row = JobQueueRepository(session).latest_in_conversation(owner, conversation_id)
            view = self.snapshot(session, row)
            run_id = row.run_id
        return self._with_result(token, view, run_id)

    def _lookup(self, token, lookup, identifier):
        """释放查询事务后才进入答案重放的鉴权事务。"""
        with self.history.db.sessions.begin() as session:
            owner = self.history.require_chat_user(session, token)
            row = lookup(JobQueueRepository(session), owner, identifier)
            view = self.snapshot(session, row)
            run_id = row.run_id
        return self._with_result(token, view, run_id)

    def owned_job(self, session, token, task_id, *, lock=False):
        """订阅和取消必须验证同一身份与归属，仅取消需要排他锁。"""
        owner = self.history.require_chat_user(session, token)
        row = JobQueueRepository(session).get_by_public_id(owner, task_id, lock=lock)
        if row is None:
            raise LookupError
        return row

    @staticmethod
    def snapshot(session, row):
        """按数据库时间折算租约过期和取消中的对外状态。"""
        if row is None:
            raise LookupError
        status = row.status
        if status in ("queued", "running"):
            now = session.scalar(select(func.clock_timestamp()))
            if row.expires <= now:
                if row.cancel_requested:
                    status = "cancelled"
                elif row.recover_until and row.recover_until > now:
                    status = "queued"
                elif row.deadline and min(row.deadline, row.queue_deadline or row.deadline) <= now:
                    status = "timed_out"
                else:
                    status = "failed"
            elif row.cancel_requested:
                status = "cancelling"
        return dict(task_id=row.task_id, conversation_id=row.conversation_id,
                    status=status, last_seq=row.last_seq,
                    failure_hint=failure_hint(row.failure_code) if status == "failed" else None,
                    question=row.pending_question if status in ("queued", "running", "cancelling") else None)

    def request_cancellation(self, token, task_id):
        """和最终提交竞争同一行锁，不能覆盖已经完成的任务。"""
        with self.history.db.sessions.begin() as session:
            row = self.owned_job(session, token, task_id, lock=True)
            view = self.snapshot(session, row)
            if view["status"] in ("queued", "running"):
                row.cancel_requested = True
                view["status"] = "cancelling"
            run_id = row.run_id
        return self._with_result(token, view, run_id)

    def _with_result(self, token, view, run_id):
        """最终交付按最新索引与当前授权重放。"""
        if view["status"] == "completed":
            if run_id is None:
                raise LookupError
            result = self.history.replay(token, view["conversation_id"], run_id)
            view["question"] = result.pop("question")
            view["result"] = result
        return view
