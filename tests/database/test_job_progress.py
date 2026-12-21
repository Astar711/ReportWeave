"""事件水位和保留期。"""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, update
from reportweave.infrastructure.database.models.jobs import JobProgress

import pytest

from reportweave.infrastructure.database.models.jobs import JobRecord
from reportweave.infrastructure.database.repositories.job_progress import JobProgressRepository
from reportweave.infrastructure.database.repositories.job_queue import JobQueueRepository
from reportweave.infrastructure.database.repositories.conversations import ConversationRepository
from reportweave.interfaces.api.settings import ApiSettings


def test_retention(access_db, enterprise):
    """过期游标须重置，清理后新事件继续递增。"""
    with access_db.sessions.begin() as s:
        owner = enterprise.user
        conv = ConversationRepository(s).create(owner)
        repo, events = JobQueueRepository(s), JobProgressRepository(s)
        number, lease, _ = repo.register(owner, conv.id, "测试", "event", ApiSettings(), uuid4())
        assert repo.claim(number, lease, ApiSettings())
        s.flush()
        events.append_stage(number, lease, "running")
        s.flush()
        with pytest.raises(TimeoutError):
            events.append_stage(number, uuid4(), "model")
        with pytest.raises(ValueError):
            events.append_stage(number, lease, "private")
        s.execute(update(JobProgress).filter_by(request_id=number).values(created_at=func.now() - timedelta(days=2)))
        events.delete_expired(86400)
        events.append_stage(number, lease, "verification")
        s.flush()
        row = s.get(JobRecord, number)
        assert events.list_after_cursor(row, 0)[0]
        assert events.list_after_cursor(row, 1)[1][0]["seq"] == 2
        s.execute(update(JobRecord).filter_by(id=number).values(cancel_requested=True))
        assert events.append_stage(number, lease, "model") is False
        assert s.get(JobRecord, number).last_seq == 2
        with pytest.raises(TimeoutError):
            events.append_stage(number, uuid4(), "model")
        repo.abandon(number, lease)


def test_expired_question_cleanup(access_db, enterprise):
    """模拟 Worker 崩溃，清理过期问题且保留活动任务。"""
    with access_db.sessions.begin() as s:
        owner = enterprise.user
        queue = JobQueueRepository(s)
        conv = ConversationRepository(s).create(owner)
        old, _, _ = queue.register(owner, conv.id, "过期正文", "old", ApiSettings(), uuid4())
        live, lease, _ = queue.register(owner, conv.id, "活动正文", "live", ApiSettings(), uuid4())
        s.execute(update(JobRecord).filter_by(id=old).values(expires=func.now() - timedelta(seconds=1)))
        queue.clear_expired_questions()
        assert s.get(JobRecord, old).pending_question is None
        assert s.get(JobRecord, live).pending_question == "活动正文"
        queue.abandon(live, lease)
        assert s.get(JobRecord, live).pending_question is None
