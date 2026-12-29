"""异步等待准入，只有已获取名额的同步问答进入专用线程池。"""

import asyncio
from contextvars import copy_context
from reportweave.observability import tracing as obs
import logging
from random import uniform
from uuid import uuid4

from reportweave.infrastructure.database.repositories.job_progress import JobProgressRepository
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

from reportweave.agent.runtime.guards import CallControl, CancellationToken, current_control
from reportweave.infrastructure.database.repositories.job_queue import JobQueueRepository

log = logging.getLogger(__name__)


def _admission_delay(misses: int) -> float:
    """准入失败时逐步减少抢锁频率，错开同批等待者，最长休眠 800 ms。"""
    ceiling = 0.1 * 2 ** min(misses, 3)
    return uniform(ceiling / 2, ceiling)


class Job:
    """请求独立的截止时间、取消信号和有限进度缓冲。"""

    def __init__(self, ticket, deadline, started):
        """进度只保留最新阶段，最终结果通过独立任务交付。"""
        self.number, self.lease, self.replay = ticket
        self.attempt = 1
        self.control = CallControl(deadline, CancellationToken())
        self.started = started
        self.progress = asyncio.Queue(maxsize=1)
        self.loop = asyncio.get_running_loop()
        self.cancelled_at = None
        self.first_progress = None
        self.admitted = None
        self.record = None

    def cancel(self):
        """断开连接只发出停止请求，不提前归还执行名额。"""
        if not self.control.token.cancelled():
            self.cancelled_at = monotonic()
            self.control.token.cancel()

    def check(self):
        """每次进入阻塞阶段前及提交前检查期限。"""
        if self.control.token.cancelled() or not self.control.remaining():
            raise TimeoutError

    def emit(self, event):
        """在线程内仅提取允许公开的阶段名。"""
        if event.event_type == "tool_finished" and obs.current.get():
            # 工具可能正常返回错误契约，不能只检查 Python 异常。
            safe_codes = {"execution_failed", "invalid_input", "repeated_call", "forbidden", "version_conflict", "timeout"}
            code = event.status if event.status in safe_codes else "other" if event.status != "success" else "success"
            obs.trace.get_current_span().add_event("tool.result", {
                "rw.status": code, "rw.hits": len(event.evidence), "rw.attempts": len(event.attempts),
                "rw.degraded": "degraded" in event.attempts})
        stage = {"model_started": "model", "tool_started": "tool",
                 "verification": "verification", "repair": "repair"}.get(event.event_type)
        if stage:
            if self.record:
                if not self.record(self, stage):
                    return
            self.loop.call_soon_threadsafe(self.publish, stage)

    def publish(self, stage):
        """慢读时合并进度，不阻塞 Agent。"""
        if self.first_progress is None:
            self.first_progress = monotonic() - self.started
        if self.progress.full():
            self.progress.get_nowait()
        self.progress.put_nowait(stage)


class JobScheduler:
    """每个应用实例一套线程池，所有实例共享数据库名额。"""

    def __init__(self, turns, limits):
        """执行线程数不超过全局上限。"""
        self.turns, self.limits = turns, limits
        self.pool = ThreadPoolExecutor(limits.capacity, thread_name_prefix="rw-chat")
        self.pending = set()
        self.closed = False

    async def submit(self, token, key, question, idem, *, background=False):
        """在发送 HTTP 响应头前完成授权、去重与限流。"""
        if self.closed:
            raise RuntimeError("服务关闭中")
        state = obs.begin_task()
        with obs.task_scope(state):
            try:
                job = await self._submit(token, key, question, idem, background)
            except BaseException as exc:
                obs.failure(obs.classify(exc))
                obs.finish_task(state, "denied")
                raise
            if background and not job.lease:
                obs.finish_task(state, "replayed")
            return job

    async def _submit(self, token, key, question, idem, background):
        """新任务把根节点交给后台执行方，幂等命中不重复计费。"""
        start = monotonic()
        ticket = await asyncio.to_thread(self.turns.register_job, token, key, question, idem, self.limits,
                                         uuid4() if background else None)
        obs.current.get().root.set_attribute("rw.request_id", ticket[0])
        job = Job(ticket, start + self.limits.chat_timeout, start)
        if background:
            if not job.lease:
                return job  # 同键命中时只返回标识，不再启动执行协程。
            job.record = self._record
        if self.closed:
            if job.lease:
                await asyncio.to_thread(self._transaction, job, JobQueueRepository.abandon)
            raise RuntimeError("服务关闭中")
        return self._launch(job, token, key, question)

    def _launch(self, job, token, key, question):
        self.pending.add(job)
        job.task = asyncio.create_task(self._run(job, token, key, question))
        job.task.add_done_callback(self._finished)
        return job

    def _recover(self):
        with self.turns.history.db.sessions.begin() as session:
            return JobQueueRepository(session).take_over(self.limits)

    async def recover_once(self):
        """新尝试保留原任务 ID、用户登录引用和数据库绝对截止时间。"""
        from reportweave.infrastructure.database.repositories.auth_sessions import LoginRef
        if self.closed:
            return None
        start = monotonic()
        item = await asyncio.to_thread(self._recover)
        if not item:
            return item
        state = obs.begin_task()
        with obs.task_scope(state):
            job = Job(item["ticket"], start + item["remaining"], start)
            job.attempt = item["attempt"]
            job.record = self._record
            state.root.set_attributes({"rw.request_id": job.number, "rw.task_id": str(item["task_id"]),
                                       "rw.attempt": job.attempt, "rw.original_trace_id": item["original_trace"] or ""})
            return self._launch(job, LoginRef(item["login"]), item["key"], item["question"])

    async def watch(self, stop):
        """每次只锁一条过期任务，异步队列仍受全局准入限制。"""
        while not stop.is_set():
            try:
                for _ in range(self.limits.capacity):
                    if stop.is_set() or await self.recover_once() is None:
                        break
            except Exception:
                log.warning("检查可恢复问答失败，稍后重试")
            try:
                await asyncio.wait_for(stop.wait(), min(1.0, self.limits.lease_seconds / 2))
            except TimeoutError:
                pass

    @staticmethod
    def _finished(task):
        """客户端已经离开时也消费任务异常，在线客户端仍可读取结果。"""
        if not task.cancelled():
            task.exception()

    def _transaction(self, job, operation, *args):
        """每次轮询独立借还连接，不把 ORM 会话跨线程传递。"""
        with self.turns.history.db.sessions.begin() as session:
            return operation(JobQueueRepository(session), job.number, job.lease, *args)

    def _record(self, job, stage):
        """仅工作线程同步落库，保证阶段顺序先于终态。"""
        with self.turns.history.db.sessions.begin() as session:
            recorded = JobProgressRepository(session).append_stage(job.number, job.lease, stage)
        if not recorded:
            job.cancel()
        return recorded

    def _execute(self, job, token, key, question):
        """使需求提取、Agent 和核验都继承入口的剩余预算。"""
        binding = current_control.set(job.control)
        try:
            job.check()
            if job.record:
                job.record(job, "running")
                job.check()
            return self.turns.execute_turn(token, key, question, job=job)
        finally:
            current_control.reset(binding)

    async def _admit(self, job):
        """首次立即检查。只在名额不足时退避，等待期间不占用连接。"""
        deadline = min(job.started + self.limits.queue_timeout, job.control.deadline)
        misses = 0
        while True:
            job.check()
            if monotonic() >= deadline:
                raise TimeoutError
            if await asyncio.to_thread(self._transaction, job, JobQueueRepository.claim, self.limits):
                return
            # claim 也负责排队续租，休眠时间须兼顾短租约以及事务已经消耗的时间。
            job.check()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            await asyncio.sleep(min(_admission_delay(misses), self.limits.lease_seconds / 3, remaining))
            misses += 1

    async def _run(self, job, token, key, question):
        """等待者不占问答线程，取消后仍为未退出的执行线程续租。"""
        state = obs.current.get()
        outcome = "failed"
        renewal_failed = False
        try:
            if job.replay:
                result = await asyncio.to_thread(self.turns.history.replay, token, key, job.replay)
                outcome = "replayed"
                return result
            with obs.span("queue.wait"):
                await self._admit(job)
            job.check()
            job.admitted = monotonic() - job.started
            if job.admitted >= self.limits.queue_timeout:
                raise TimeoutError
            job.publish("running")
            state.root.set_attribute("rw.queue_ms", job.admitted * 1000)
            future = job.loop.run_in_executor(self.pool, copy_context().run, self._execute, job, token, key, question)
            # 后台任务最多隔一秒检查一次跨进程取消信号。
            interval = self.limits.lease_seconds / 3
            if job.record:
                interval = min(1, interval)
            while not future.done():
                done, _ = await asyncio.wait([future], timeout=interval)
                if not done:
                    try:
                        stop = await asyncio.to_thread(self._transaction, job, JobQueueRepository.renew,
                                                       self.limits.lease_seconds, self.limits.recovery_seconds)
                        if stop:
                            job.cancel()  # 继续续租，直到底层同步调用实际退出。
                    except Exception:
                        # 租约失效后禁止继续写入，仍等待底层调用退出。
                        renewal_failed = True
                        job.cancel()
                        break
            result = await future
            outcome = "completed"
            return result
        except TimeoutError:
            obs.failure("cancelled" if job.control.token.cancelled() else "timeout")
            outcome = "cancelled" if job.control.token.cancelled() else "timed_out"
            raise
        except Exception as exc:
            code = obs.classify(exc)
            if job.control.token.cancelled():
                outcome = "cancelled"
                obs.failure("cancelled")
            elif code != "unknown" or not state.reason:
                obs.failure(code)
            raise
        finally:
            try:
                if job.lease and outcome != "completed":
                    if renewal_failed:
                        outcome = "failed"
                        obs.failure("lease_lost")
                    final = await asyncio.to_thread(self._transaction, job, JobQueueRepository.abandon, outcome)
                    if final in ("completed", "failed", "cancelled", "timed_out"):
                        outcome = final
                    if outcome == "cancelled" and state.reason != "cancelled":
                        obs.failure("cancelled")
            finally:
                obs.finish_task(state, outcome)
                self.pending.discard(job)
                now = monotonic()
                log.info("chat id=%s outcome=%s queue=%s progress=%s total=%.3f cancel_exit=%s",
                         job.number, outcome, job.admitted,
                         job.first_progress, now - job.started,
                         now - job.cancelled_at if job.cancelled_at else None)

    async def close(self):
        """先停止接收并通知取消，再释放线程池和共享资源。"""
        self.closed = True
        jobs = tuple(self.pending)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*(job.task for job in jobs), return_exceptions=True)
        self.pool.shutdown()
