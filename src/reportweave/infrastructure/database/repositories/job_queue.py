"""调度只用短事务。模型执行和排队等待期间不持有数据库连接。"""

from reportweave.observability import tracing as obs
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import and_, case, func, select, update

from ..models.jobs import JobRecord as Row


class QueueFull(Exception):
    """用户频率或排队数已达上限。"""


class RequestConflict(Exception):
    """同一幂等键对应不同问题。"""


class InProgress(Exception):
    """已有相同请求在排队或执行。"""


class JobQueueRepository:
    """所有 Worker 共用 PostgreSQL 时钟和准入锁。"""

    def __init__(self, session):
        """由调用方决定提交或回滚。"""
        self.s = session

    def _lock(self):
        """串行化检查与占位，避免两个进程同时拿走最后一个名额。"""
        self.s.execute(select(func.pg_advisory_xact_lock(730035)))
        return self.s.scalar(select(func.clock_timestamp()))

    def register(self, owner, conv, question, key, limits, task_id=None):
        """已完成请求只返回轮次标识，由应用层重新鉴权。"""
        now = self._lock()
        key_hash = sha256((key or uuid4().hex).encode()).hexdigest()
        digest = sha256(question.encode()).hexdigest()
        old = self.s.scalar(select(Row).filter_by(conversation_id=conv, key_hash=key_hash).with_for_update())
        if old:
            if old.user_id != owner or old.digest != digest:
                raise RequestConflict
            if old.trace_id and obs.current.get():
                obs.current.get().root.set_attribute("rw.original_trace_id", old.trace_id)
            if task_id is not None or old.task_id is not None:
                if task_id is None or old.task_id is None:
                    raise RequestConflict
                # 失败也返回原任务，只有换键才能发起新推理。
                return old.id, None, None
            if old.status == "completed":
                if not old.run_id:
                    raise LookupError
                return old.id, None, old.run_id
            if old.status in ("queued", "running") and old.expires > now:
                raise InProgress
            # 失败重试排在队尾，旧记录继续计入分钟限额。
            old.key_hash = uuid4().hex
            old.status = "failed"
            self.s.flush()
        count = select(func.count()).select_from(Row)
        active = count.where(Row.status.in_(("queued", "running")), Row.expires > now)
        if (self.s.scalar(count.where(Row.user_id == owner, Row.created_at > now - timedelta(minutes=1)))
                >= limits.chat_rate or self.s.scalar(active.where(Row.conversation_id == conv)) >= limits.queue_size
                or self.s.scalar(active.where(Row.user_id == owner)) >= limits.user_parallel + limits.queue_size):
            raise QueueFull
        if self.s.scalar(active) >= limits.capacity + limits.backlog:
            raise RuntimeError("服务繁忙")
        state = obs.current.get()
        if state and task_id:
            state.root.set_attribute("rw.task_id", str(task_id))
        row = Row(trace_id=state.trace_id if state else None, pending_question=question if task_id else None, task_id=task_id, user_id=owner, conversation_id=conv, key_hash=key_hash, digest=digest,
                  status="queued", lease=uuid4(), expires=now + timedelta(seconds=limits.lease_seconds))
        self.s.add(row)
        self.s.flush()
        return row.id, row.lease, None

    def claim(self, number, lease, limits):
        """只有会话队首且仍有用户和全局名额时才转为运行中。"""
        now = self._lock()
        row = self.s.get(Row, number, with_for_update=True)
        if not row or row.cancel_requested or row.lease != lease or row.status != "queued" or row.expires <= now:
            raise TimeoutError
        row.expires = now + timedelta(seconds=limits.lease_seconds)
        active = select(func.count()).select_from(Row).where(Row.expires > now)
        previous = active.where(Row.conversation_id == row.conversation_id, Row.id < number,
                                Row.status.in_(("queued", "running")))
        running = active.where(Row.status == "running")
        if (self.s.scalar(previous) or self.s.scalar(running) >= limits.capacity
                or self.s.scalar(running.where(Row.user_id == row.user_id)) >= limits.user_parallel):
            return False
        row.status = "running"
        return True

    def renew(self, number, lease, seconds):
        """过期租约不可复活，即使原 Worker 重新连上数据库。"""
        now = func.clock_timestamp()
        result = self.s.execute(update(Row).filter_by(id=number, lease=lease, status="running")
                                .where(Row.expires > now).values(expires=now + timedelta(seconds=seconds)))
        if not result.rowcount:
            raise TimeoutError
        return self.s.scalar(select(Row.cancel_requested).where(Row.id == number))

    def complete(self, number, lease, run_id):
        """与轮次插入共用事务，失去执行权时回滚整轮。"""
        result = self.s.execute(update(Row).filter_by(id=number, lease=lease, status="running")
                                .where(Row.expires > func.clock_timestamp(), ~Row.cancel_requested)
                                .values(status="completed", run_id=run_id, pending_question=None))
        if not result.rowcount:
            raise TimeoutError

    def abandon(self, number, lease, status="failed"):
        """只清理自己的未完成记录，提交后断连不能撤销成功结果。"""
        self.s.execute(update(Row).filter_by(id=number, lease=lease)
                       .where(Row.status.in_(("queued", "running"))).values(
                           **obs.diagnostics(), pending_question=None, status=case((Row.cancel_requested, "cancelled"), else_=status)))

    @staticmethod
    def _owned_jobs(owner):
        """只允许读取本人通过后台接口创建的任务。"""
        return select(Row).filter_by(user_id=owner).where(Row.task_id.is_not(None))

    def get_by_number(self, owner, number):
        """受理后按内部入队编号查快照。"""
        return self.s.scalar(self._owned_jobs(owner).filter_by(id=number))

    def get_by_public_id(self, owner, task_id, *, lock=False):
        """对外使用 UUID，仅取消时与最终提交竞争同一行锁。"""
        query = self._owned_jobs(owner).filter_by(task_id=task_id)
        return self.s.scalar(query.with_for_update() if lock else query)

    def latest_in_conversation(self, owner, conversation_id):
        """活动任务优先，同组按提交顺序倒排。"""
        active = and_(Row.status.in_(("queued", "running")), Row.expires > func.now())
        query = self._owned_jobs(owner).filter_by(conversation_id=conversation_id)
        return self.s.scalar(query.order_by(active.desc(), Row.id.desc()).limit(1))

    def clear_expired_questions(self):
        """崩溃时没有正常退出回调，按数据库租约清理遗留正文。"""
        self.s.execute(update(Row).where(Row.pending_question.is_not(None),
                                         Row.expires <= func.clock_timestamp()).values(pending_question=None))

    def conversation_summaries(self, owner, conversation_ids):
        """一个查询返回各会话优先展示的任务，只选状态字段。"""
        live = Row.expires > func.now()
        running = Row.status.in_(("running", "queued"))
        status = case(
            (~running, Row.status),
            (~live & Row.cancel_requested, "cancelled"),
            (~live, "failed"),
            (Row.cancel_requested, "cancelling"),
            else_=Row.status,
        ).label("status")
        rank = func.row_number().over(partition_by=Row.conversation_id,
                                      order_by=((running & live).desc(), Row.id.desc())).label("rank")
        ranked = (select(Row.conversation_id, Row.task_id, status, rank)
                  .where(Row.user_id == owner, Row.task_id.is_not(None), Row.conversation_id.in_(conversation_ids))
                  .subquery())
        query = select(ranked.c.conversation_id, ranked.c.task_id, ranked.c.status).where(ranked.c.rank == 1)
        return self.s.execute(query).mappings().all()
