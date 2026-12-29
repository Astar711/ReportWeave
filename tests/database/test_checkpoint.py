"""使用真实的独立事务检验执行权和会话顺序。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from reportweave.application.conversation.history import ConversationHistory
from reportweave.application.execution.checkpoints import admission, owned, validate
from reportweave.application.execution.job_control import JobControl
from reportweave.domain.access import AccessDenied
from reportweave.infrastructure.database.models.jobs import JobRecord
from reportweave.infrastructure.database.repositories.auth_sessions import LoginRef
from reportweave.infrastructure.database.repositories.conversations import ConversationRepository
from reportweave.infrastructure.database.repositories.job_progress import JobProgressRepository
from reportweave.infrastructure.database.repositories.job_queue import JobQueueRepository
from reportweave.interfaces.api.settings import ApiSettings

limits = ApiSettings()


def enqueue(s, db, e, *, queued=False):
    history = ConversationHistory(db, e.docs, lambda: e.manifest)
    options = admission(history, s, e.token, e.user)
    conv = ConversationRepository(s).create(e.user)
    queue = JobQueueRepository(s)
    number, lease, _ = queue.register(e.user, conv.id, "原问", "idem", limits, uuid4(), **options)
    if not queued:
        assert queue.claim(number, lease, limits)
    row = s.get(JobRecord, number)
    row.expires = func.clock_timestamp() - timedelta(seconds=1)
    return row, history


@pytest.mark.parametrize("queued", [True, False])
def test_one_winner_and_late_writes(access_db, enterprise, queued):
    with access_db.sessions.begin() as s:
        row, history = enqueue(s, access_db, enterprise, queued=queued)
        n, lease, deadline, conv = row.id, row.lease, row.deadline, row.conversation_id
        s.flush()
        assert JobControl.snapshot(s, row)["status"] == "queued"
        queue = JobQueueRepository(s)
        assert queue.register(enterprise.user, conv, "原问", "idem", limits, uuid4()) == (n, None, None)
        other, second, _ = queue.register(enterprise.user, conv, "后问", "later", limits)
        assert not queue.claim(other, second, limits)
    gate = Barrier(2)

    def compete(_):
        with access_db.sessions.begin() as s:
            gate.wait(timeout=4)
            return JobQueueRepository(s).take_over(limits)

    with ThreadPoolExecutor(2) as pool:
        winner, = [t for t in pool.map(compete, range(2)) if t]
    assert winner["attempt"] == 2
    new = winner["ticket"][1]
    assert new != lease and winner["ticket"][0] == n
    with access_db.sessions.begin() as s:
        queue = JobQueueRepository(s)
        assert queue.claim(n, new, limits)
        s.flush()
        row = s.get(JobRecord, n)
        assert row.deadline == deadline
        assert history.require_chat_user(s, LoginRef(winner["login"])) == enterprise.user
        with pytest.raises(TimeoutError):
            queue.renew(n, lease, 15)
        with pytest.raises(TimeoutError):
            queue.complete(n, lease, uuid4().hex)
        with pytest.raises(TimeoutError):
            JobProgressRepository(s).append_stage(n, lease, "tool")
        with pytest.raises(TimeoutError):
            owned(s, SimpleNamespace(number=n, lease=lease, attempt=1))
        assert queue.abandon(n, lease) is None
        assert row.status == "running" and row.checkpoint
        assert not queue.claim(other, second, limits)
        assert queue.abandon(n, new) == "failed"
        assert queue.claim(other, second, limits)
        queue.abandon(other, second)
        s.refresh(row)
        assert row.checkpoint is row.login_id is row.pending_question is None


@pytest.mark.parametrize("condition,expected", [
    ("cancel", "cancelled"), ("queue", "timed_out"), ("overall", "timed_out"),
    ("attempts", "failed"), ("window", "failed")])
def test_no_revival(access_db, enterprise, condition, expected):
    with access_db.sessions.begin() as s:
        row, _ = enqueue(s, access_db, enterprise, queued=condition=="queue")
        past = s.scalar(select(func.clock_timestamp())) - timedelta(seconds=2)
        if condition == "cancel":
            row.cancel_requested = True
        if condition == "attempts":
            row.attempt = limits.max_attempts
        if condition in {"queue", "overall", "window"}:
            row.recover_until = past
            if condition == "queue":
                row.queue_deadline = past
            if condition == "overall":
                row.deadline = past
        s.flush()
        assert JobQueueRepository(s).take_over(limits) is False
        assert row.status == expected and not row.pending_question and not row.login_id and not row.checkpoint
        assert JobQueueRepository(s).take_over(limits) is None


def test_permission_shrink_and_login_substitution(access_db, enterprise):
    from reportweave.domain.auth import AuthenticationError
    e = enterprise
    with access_db.sessions.begin() as s:
        row, history = enqueue(s, access_db, e)
        n, login, checkpoint, key = row.id, row.login_id, row.checkpoint, row.conversation_id
        assert checkpoint["allowed"] == ["a"]
    e.kb.add_document(e.operator, e.library, "b")
    with access_db.sessions.begin() as s:
        validate(s, history, e.user, key, checkpoint)
        assert checkpoint["allowed"] == ["a"]
        with pytest.raises(AuthenticationError):
            history.require_chat_user(s, str(login))  # 外部字符串不能伪造服务端引用
    e.access.grants.set_grant(e.admin,e.user,e.library,enabled=False)
    with access_db.sessions.begin() as s:
        with pytest.raises(AccessDenied):
            validate(s,history,e.user,key,checkpoint)
        row = s.get(JobRecord,n)
        row.cancel_requested = True
        s.flush()
        assert JobQueueRepository(s).take_over(limits) is False
