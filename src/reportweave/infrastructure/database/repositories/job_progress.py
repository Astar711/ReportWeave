"""跨进程共享进度。"""

from datetime import timedelta

from sqlalchemy import delete, func, select, update

from ..models.jobs import JobProgress, JobRecord


class JobProgressRepository:
    """复用调用方的短事务。"""

    def __init__(self, session):
        """不在事务外缓存 ORM 对象。"""
        self.s = session

    def append_stage(self, number, lease, stage):
        """行锁串行化分配序号与插入事件，拒绝失效执行者。"""
        if stage not in {"running", "model", "tool", "verification", "repair"}:
            raise ValueError("无效阶段")
        seq = self.s.scalar(update(JobRecord).filter_by(id=number, lease=lease, status="running")
                            .where(JobRecord.expires > func.clock_timestamp(), ~JobRecord.cancel_requested)
                            .values(last_seq=JobRecord.last_seq + 1).returning(JobRecord.last_seq))
        if seq is None:
            # 取消可能先于工作线程的下一次心跳。仅同一有效租约收到取消时停止写进度。
            cancelled = self.s.scalar(select(JobRecord.cancel_requested)
                                      .filter_by(id=number, lease=lease, status="running")
                                      .where(JobRecord.expires > func.clock_timestamp()))
            if cancelled:
                return False
            raise TimeoutError
        self.s.add(JobProgress(request_id=number, seq=seq, stage=stage))
        return True

    def list_after_cursor(self, row, after):
        """读取快照水位以内的事件，区分记录已清理与尚无事件。"""
        events = self.s.scalars(select(JobProgress).filter_by(request_id=row.id)
                                .where(JobProgress.seq > after, JobProgress.seq <= row.last_seq)
                                .order_by(JobProgress.seq).limit(64)).all()
        gap = after > row.last_seq or (after < row.last_seq and (not events or events[0].seq != after + 1))
        return gap, [dict(seq=e.seq, stage=e.stage, elapsed_ms=max(0, int(
            (e.created_at - row.created_at).total_seconds() * 1000))) for e in events]

    def delete_expired(self, seconds):
        """保留请求水位与最终交付。"""
        self.s.execute(delete(JobProgress).where(JobProgress.created_at < func.now() - timedelta(seconds=seconds)))
