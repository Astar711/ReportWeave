"""任务进度的断线补发与保留期维护。"""

from reportweave.observability import tracing as obs
import asyncio
import logging

from reportweave.infrastructure.database.repositories.job_queue import JobQueueRepository
from reportweave.infrastructure.database.repositories.job_progress import JobProgressRepository


class ProgressReplay:
    """可由任意 Worker 提供重放，不持有执行线程。"""

    def __init__(self, jobs, retention):
        """清理与订阅共享数据库，保留期限来自服务配置。"""
        self.jobs = jobs
        self.db = jobs.history.db
        self.retention = retention

    def read_after(self, token, task_id, after):
        """同一事务内校验归属，按快照水位读取一页进度。"""
        with self.db.sessions.begin() as session:
            row = self.jobs.owned_job(session, token, task_id)
            if row.trace_id:
                obs.trace.get_current_span().set_attribute("rw.original_trace_id", row.trace_id)
            view = self.jobs.snapshot(session, row)
            gap, events = JobProgressRepository(session).list_after_cursor(row, after)
            return view, gap, events

    def purge_expired(self):
        """删除超过保留期的事件。"""
        with self.db.sessions.begin() as s:
            JobQueueRepository(s).clear_expired_questions()
            JobProgressRepository(s).delete_expired(self.retention)

    async def maintain(self, stop):
        """在应用关闭前等当前清理事务结束。"""
        while not stop.is_set():
            try:
                await asyncio.to_thread(self.purge_expired)
            except Exception:
                logging.getLogger(__name__).exception("任务事件清理失败")
            try:
                await asyncio.wait_for(stop.wait(), min(300, self.retention))
            except TimeoutError:
                continue
