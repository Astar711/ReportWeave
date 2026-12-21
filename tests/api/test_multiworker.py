"""通过真正的独立 Python 进程验证共享调度，不加载 GPU 模型。"""

from multiprocessing import get_context

import pytest
from sqlalchemy import func, update

from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.models.jobs import JobRecord
from reportweave.infrastructure.database.repositories.job_queue import JobQueueRepository, InProgress
from reportweave.infrastructure.database.settings import DatabaseSettings
from reportweave.interfaces.api.settings import ApiSettings


def worker(name, owner, key, results):
    """子进程独立连接隔离库，尝试重复登记和获取执行权。"""
    db = Database(DatabaseSettings.load().model_copy(update={"name": name}))
    limits = ApiSettings(capacity=1, lease_seconds=90)
    try:
        with db.sessions.begin() as s:
            try:
                JobQueueRepository(s).register(owner, key, "第一轮", "first", limits)
            except InProgress:
                results.put("duplicate")
        with db.sessions.begin() as s:
            number, lease, _ = JobQueueRepository(s).register(owner, key, "第二轮", "second", limits)
        with db.sessions.begin() as s:
            results.put((number, lease, JobQueueRepository(s).claim(number, lease, limits)))
            s.execute(update(JobRecord).filter_by(conversation_id=key, status="running")
                      .values(cancel_requested=True))
    finally:
        db.close()


def test_worker_recovery(web, enterprise, access_db):
    """模拟进程失联和租约过期，确认旧执行者不能续期或完成。"""
    from uuid import UUID
    with web.client(enterprise.token) as c:
        key = UUID(c.post("/api/v1/conversations").json()["id"])
    limits = ApiSettings(capacity=1, lease_seconds=90)
    with access_db.sessions.begin() as s:
        first, lease, _ = JobQueueRepository(s).register(enterprise.user, key, "第一轮", "first", limits)
        assert JobQueueRepository(s).claim(first, lease, limits)
    ctx = get_context("spawn")
    results = ctx.Queue()
    child = ctx.Process(target=worker, args=(access_db.engine.url.database, enterprise.user, key, results))
    child.start()
    child.join(30)
    assert child.exitcode == 0
    assert results.get(timeout=2) == "duplicate"
    second, next_lease, acquired = results.get(timeout=2)
    assert not acquired
    with access_db.sessions.begin() as s:
        assert JobQueueRepository(s).renew(first, lease, 90) is True
        s.execute(update(JobRecord).filter_by(id=first).values(expires=func.clock_timestamp()))
        repo = JobQueueRepository(s)
        assert repo.claim(second, next_lease, limits)
        repo.renew(second, next_lease, 10)
        with pytest.raises(TimeoutError):
            repo.renew(first, lease, 10)
        with pytest.raises(TimeoutError):
            repo.complete(first, lease, "invalid")
        repo.abandon(second, next_lease)
