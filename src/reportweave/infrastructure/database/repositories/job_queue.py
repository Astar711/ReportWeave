"""调度只用短事务。模型执行和排队等待期间不持有数据库连接。"""

from reportweave.observability import tracing as obs
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import and_, case, func, or_, select, update

from ..models.jobs import JobRecord as Row


ACTIVE = ("queued", "running")
CLEAN = dict(checkpoint=None, login_id=None, pending_question=None, recover_until=None)


def reserved(now):
    """旧任务只看租约。可接管的任务在有限窗口内保留队首和积压名额。"""
    return or_(Row.expires > now, and_(~Row.cancel_requested, Row.recover_until.is_not(None), Row.recover_until > now))


def _extend(row, now, seconds, recovery):
    row.expires = now + timedelta(seconds=seconds)
    if row.deadline:
        row.expires = min(row.expires, row.deadline, row.queue_deadline or row.deadline)
        row.recover_until = min(row.deadline, row.queue_deadline or row.deadline,
                                row.expires + timedelta(seconds=recovery))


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

    def register(self, owner, conv, question, key, limits, task_id=None, *, login_id=None, checkpoint=None):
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
        active = count.where(Row.status.in_(ACTIVE), reserved(now))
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
        if task_id and login_id and checkpoint:
            row.login_id = login_id
            row.deadline = now + timedelta(seconds=limits.chat_timeout)
            row.queue_deadline = min(row.deadline, now + timedelta(seconds=limits.queue_timeout))
            row.checkpoint = checkpoint
            _extend(row, now, limits.lease_seconds, limits.recovery_seconds)
        self.s.add(row)
        self.s.flush()
        return row.id, row.lease, None

    def claim(self, number, lease, limits):
        """只有会话队首且仍有用户和全局名额时才转为运行中。"""
        now = self._lock()
        row = self.s.get(Row, number, with_for_update=True)
        if not row or row.cancel_requested or row.lease != lease or row.status != "queued" or row.expires <= now:
            raise TimeoutError
        _extend(row, now, limits.lease_seconds, limits.recovery_seconds)
        previous = select(func.count()).select_from(Row).where(
            Row.conversation_id == row.conversation_id, Row.id < number, Row.status.in_(ACTIVE), reserved(now))
        running = select(func.count()).select_from(Row).where(Row.status == "running", Row.expires > now)
        if (self.s.scalar(previous) or self.s.scalar(running) >= limits.capacity
                or self.s.scalar(running.where(Row.user_id == row.user_id)) >= limits.user_parallel):
            return False
        row.status = "running"
        row.queue_deadline = None
        _extend(row, now, limits.lease_seconds, limits.recovery_seconds)
        return True

    def renew(self, number, lease, seconds, recovery=45):
        """过期租约不可复活，即使原 Worker 重新连上数据库。"""
        now = func.clock_timestamp()
        until = func.least(Row.deadline, now + timedelta(seconds=seconds))
        result = self.s.execute(update(Row).filter_by(id=number, lease=lease, status="running")
                                .where(Row.expires > now).values(expires=until, recover_until=case(
                                    (Row.deadline.is_not(None), func.least(Row.deadline, until + timedelta(seconds=recovery))))))
        if not result.rowcount:
            raise TimeoutError
        return self.s.scalar(select(Row.cancel_requested).where(Row.id == number))

    def complete(self, number, lease, run_id):
        """与轮次插入共用事务，失去执行权时回滚整轮。"""
        result = self.s.execute(update(Row).filter_by(id=number, lease=lease, status="running")
                                .where(Row.expires > func.clock_timestamp(), ~Row.cancel_requested)
                                .values(status="completed", run_id=run_id, **CLEAN))
        if not result.rowcount:
            raise TimeoutError

    def abandon(self, number, lease, status="failed"):
        """只清理自己的未完成记录，提交后断连不能撤销成功结果。"""
        # 取消可以来自另一个 Worker。用同一条 UPDATE 的终态结束追踪，避免先读后写的竞态。
        details = obs.diagnostics()
        code = details.pop("failure_code", None)
        final = self.s.scalar(update(Row).filter_by(id=number, lease=lease)
                              .where(Row.status.in_(ACTIVE), or_(Row.deadline.is_(None),
                                     Row.expires > func.clock_timestamp(), Row.cancel_requested,
                                     Row.deadline <= func.clock_timestamp())).values(
            **details, **CLEAN,
            failure_code=case((Row.cancel_requested, "cancelled"), else_=code),
            status=case((Row.cancel_requested, "cancelled"), else_=status)).returning(Row.status))
        if final is None:
            # 写入已完成时，迟到的异常或取消不能重新标记任务。
            final = self.s.scalar(select(Row.status).filter_by(id=number, lease=lease))
        return final

    def take_over(self, limits):
        """只改变队列内的执行权。重新运行仍经 claim 的顺序和配额检查。"""
        now = self.s.scalar(select(func.clock_timestamp()))
        row = self.s.scalar(select(Row).where(Row.status.in_(ACTIVE), Row.expires <= now,
                            Row.login_id.is_not(None)).order_by(Row.id).limit(1)
                            .with_for_update(skip_locked=True))
        if row is None:
            return None
        if (row.cancel_requested or not row.recover_until or row.recover_until <= now
                or row.attempt >= limits.max_attempts or not row.pending_question or not row.checkpoint):
            expired = row.deadline <= now or (row.queue_deadline and row.queue_deadline <= now)
            row.status = "cancelled" if row.cancel_requested else "timed_out" if expired else "failed"
            row.failure_code = ("recovery_exhausted" if row.status == "failed" else row.status)
            for key in CLEAN:
                setattr(row, key, None)
            return False
        row.lease = uuid4()
        row.attempt += 1
        row.status = "queued"
        _extend(row, now, limits.lease_seconds, limits.recovery_seconds)
        return dict(ticket=(row.id, row.lease, None), attempt=row.attempt, login=row.login_id,
                    key=row.conversation_id, question=row.pending_question, task_id=row.task_id,
                    remaining=(row.deadline - now).total_seconds(), original_trace=row.trace_id)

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
        active = and_(Row.status.in_(ACTIVE), reserved(func.now()))
        query = self._owned_jobs(owner).filter_by(conversation_id=conversation_id)
        return self.s.scalar(query.order_by(active.desc(), Row.id.desc()).limit(1))

    def clear_expired_questions(self):
        """崩溃时没有正常退出回调，按数据库租约清理遗留正文。"""
        self.s.execute(update(Row).where(Row.pending_question.is_not(None), Row.login_id.is_(None),
                                         Row.expires <= func.clock_timestamp()).values(pending_question=None))

    def conversation_summaries(self, owner, conversation_ids):
        """一个查询返回各会话优先展示的任务，只选状态字段。"""
        live = Row.expires > func.now()
        waiting = reserved(func.now())
        running = Row.status.in_(("running", "queued"))
        status = case(
            (~running, Row.status),
            (~live & Row.cancel_requested, "cancelled"),
            (~live & waiting, "queued"),
            (~live & or_(Row.deadline <= func.now(), Row.queue_deadline <= func.now()), "timed_out"),
            (~live, "failed"),
            (Row.cancel_requested, "cancelling"),
            else_=Row.status,
        ).label("status")
        rank = func.row_number().over(partition_by=Row.conversation_id,
                                      order_by=((running & waiting).desc(), Row.id.desc())).label("rank")
        ranked = (select(Row.conversation_id, Row.task_id, status, rank)
                  .where(Row.user_id == owner, Row.task_id.is_not(None), Row.conversation_id.in_(conversation_ids))
                  .subquery())
        query = select(ranked.c.conversation_id, ranked.c.task_id, ranked.c.status).where(ranked.c.rank == 1)
        return self.s.execute(query).mappings().all()
