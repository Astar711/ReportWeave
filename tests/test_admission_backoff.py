"""数据库准入的等待策略。使用虚拟时钟检查边界，不依赖本机负载。"""
import asyncio
from types import SimpleNamespace

import pytest

from reportweave.application.execution import job_scheduler as scheduler
from reportweave.interfaces.api.settings import ApiSettings


def test_admission_jitter(monkeypatch):
    """第一次排队后仍快速复查，长期等待时增加间隔并保留抖动。"""
    monkeypatch.setattr(scheduler, "uniform", lambda lo, hi: (lo, hi))
    assert [scheduler._admission_delay(n) for n in (0, 1, 2, 3, 1000)] == [
        (0.05, 0.1), (0.1, 0.2), (0.2, 0.4), (0.4, 0.8), (0.4, 0.8)
    ]


def simulate(monkeypatch, *, attempts, lease=15, queue=30, total=120, latency=0):
    """替换数据库事务和等待，保留真实的调度循环。"""
    now = 0.0
    waits, claims = [], []
    responses = iter(attempts)

    def claim(*args):
        nonlocal now
        claims.append(now)
        now += latency
        return next(responses)

    async def sleep(delay):
        nonlocal now
        waits.append(delay)
        now += delay

    monkeypatch.setattr(scheduler, "monotonic", lambda: now)
    monkeypatch.setattr(scheduler, "uniform", lambda lo, hi: hi)
    monkeypatch.setattr(scheduler.asyncio, "sleep", sleep)
    app = SimpleNamespace(limits=ApiSettings(lease_seconds=lease, queue_timeout=queue), _transaction=claim)
    job = SimpleNamespace(started=0, control=SimpleNamespace(deadline=total), check=lambda: None)
    try:
        asyncio.run(scheduler.JobScheduler._admit(app, job))
    except TimeoutError:
        return claims, waits, "timeout"
    return claims, waits, "admitted"


def test_no_sleep_for_free_slot(monkeypatch):
    assert simulate(monkeypatch, attempts=[True]) == ([0], [], "admitted")


def test_short_lease(monkeypatch):
    claims, waits, outcome = simulate(monkeypatch, attempts=[False] * 5 + [True], lease=0.45)
    assert outcome == "admitted" and len(claims) == 6
    assert waits == pytest.approx([0.1, 0.15, 0.15, 0.15, 0.15])


@pytest.mark.parametrize("queue,total", [(0.25, 120), (30, 0.25)])
def test_nearer_deadline_includes_sql_time(monkeypatch, queue, total):
    claims, waits, outcome = simulate(monkeypatch, attempts=[False, False], queue=queue, total=total, latency=0.05)
    assert outcome == "timeout" and len(claims) == 2
    assert waits == pytest.approx([0.1, 0.05])


def test_no_more_sleep_after_slow_transaction(monkeypatch):
    assert simulate(monkeypatch, attempts=[False], queue=0.5, latency=0.6) == ([0], [], "timeout")
