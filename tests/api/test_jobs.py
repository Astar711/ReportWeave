"""真实数据库、模拟模型，覆盖浏览器重连和跨实例操作。"""

from threading import Event
from uuid import UUID

from sqlalchemy import select
from reportweave.infrastructure.database.models.jobs import JobRecord

from langchain_core.messages import AIMessage

from reportweave.domain.access import Role
from reportweave.observability import tracing as obs

BASE = "/api/v1/chat-tasks"


def submit_args(client):
    """创建一轮可幂等重试的问答。"""
    key = client.post("/api/v1/conversations").json()["id"]
    return dict(json={"conversation_id": key, "question": "财务分析"}, headers={"Idempotency-Key": "one"})


def test_replay(web, enterprise, employee_factory, access_db):
    """不依赖初始订阅，重连只补发新事件，外部员工不能观察或取消。"""
    uid, token = employee_factory()
    enterprise.access.roles.set_role(enterprise.admin, uid, Role.EMPLOYEE, enabled=True)
    with web.client(enterprise.token) as a, web.client(enterprise.token) as b, web.client(token) as other:
        assert "chat:ask" in a.get("/api/v1/auth/me").json()["permissions"]
        args = submit_args(a)
        task = a.post(BASE, **args).json()["task_id"]
        url = BASE + "/" + task
        stream = b.get(url + "/events")
        assert "id: 1\nevent: progress\n" in stream.text and "event: end" in stream.text
        assert "财务分析" not in stream.text
        assert "id: 1\n" not in b.get(url + "/events?after=1").text
        assert "event: reset" in b.get(url + "/events?after=999").text
        assert b.get(BASE, params={"conversation_id": args["json"]["conversation_id"]}).json()["result"]["answer"] == "回答"
        assert b.post(BASE, **args).json()["task_id"] == task
        args["json"]["question"] = "冲突"
        assert b.post(BASE, **args).status_code == 409
        assert web.invoke.call_count == 1
        key = args["json"]["conversation_id"]
        assert other.get(BASE + "/summary", params={"conversation_id": key}).json() == []
        assert b.get(url).json()["question"] == "财务分析"
        with access_db.sessions() as session:
            row = session.scalar(select(JobRecord).filter_by(task_id=UUID(task)))
            assert row.status == "completed" and row.pending_question is None
        assert b.post(url + "/cancel").json()["status"] == "completed"
        assert other.get(url).status_code == other.get(url + "/events").status_code == 404
        assert other.post(url + "/cancel").status_code == 404


def test_cancel(web, enterprise, access_db, monkeypatch):
    """另一个应用发起取消，同步模型尚未退出时不能提前完成。"""
    entered, release = Event(), Event()
    finished = {}
    original = obs.finish_task

    def collect(state, status):
        finished[state.trace_id] = status
        original(state, status)

    monkeypatch.setattr(obs, "finish_task", collect)

    def blocked(*args, **kwargs):
        """模拟一个暂时无法打断的同步调用。"""
        entered.set()
        assert release.wait(10)
        return AIMessage(content="不得交付")

    web.invoke.side_effect = blocked
    with web.client(enterprise.token) as a, web.client(enterprise.token) as b:
        assert "chat:ask" in a.get("/api/v1/auth/me").json()["permissions"]
        args = submit_args(a)
        task = a.post(BASE, **args).json()["task_id"]
        url = BASE + "/" + task
        try:
            assert entered.wait(5)
            key = args["json"]["conversation_id"]
            assert b.get(BASE, params={"conversation_id": key}).json()["question"] == "财务分析"
            summary = b.get(BASE + "/summary", params={"conversation_id": key}).json()
            assert summary == [dict(conversation_id=key, task_id=task, status="running")]
            assert b.post(BASE, **args).json()["task_id"] == task
            queued = b.post(BASE, json=args["json"], headers={"Idempotency-Key": "second"}).json()
            second = BASE + "/" + queued["task_id"]
            assert b.post(second + "/cancel").json()["status"] == "cancelling"
            assert "cancelled" in b.get(second + "/events").text
            assert b.get(BASE, params={"conversation_id": args["json"]["conversation_id"]}).json()["task_id"] == task
            assert b.post(url + "/cancel").json()["status"] == "cancelling"
        finally:
            release.set()
        assert "cancelled" in b.get(url + "/events").text
        assert b.get(url).json()["result"] is None
        with access_db.sessions() as session:
            assert session.scalar(select(JobRecord.pending_question).filter_by(task_id=UUID(task))) is None
        assert web.invoke.call_count == 1
    with access_db.sessions() as session:
        for tid in (task, queued["task_id"]):
            row = session.scalar(select(JobRecord).filter_by(task_id=UUID(tid)))
            assert row.status == row.failure_code == finished[row.trace_id] == "cancelled"
            assert row.run_id is None


def test_timeout_is_not_user_cancellation(web, enterprise, access_db, monkeypatch):
    finished = {}
    original = obs.finish_task

    def collect(state, status):
        finished[state.trace_id] = status
        original(state, status)

    monkeypatch.setattr(obs, "finish_task", collect)
    web.invoke.side_effect = TimeoutError
    with web.client(enterprise.token) as client:
        task = client.post(BASE, **submit_args(client)).json()["task_id"]
        url = BASE + "/" + task
        assert "timed_out" in client.get(url + "/events").text
        assert client.get(url).json()["status"] == "timed_out"
    with access_db.sessions() as session:
        row = session.scalar(select(JobRecord).filter_by(task_id=UUID(task)))
        assert row.status == finished[row.trace_id] == "timed_out"
        assert not row.cancel_requested and row.run_id is None


def test_revoked_result(web, enterprise):
    """资料撤权后不能从详情或同键重试取得旧答案。"""
    tool = dict(id="call", name="search_report_content",
                args=dict(stock_code="000858", report_year=2024, query="营收"))
    web.invoke.side_effect = [AIMessage(content="", tool_calls=[tool]), AIMessage(content="敏感结果")]
    with web.client(enterprise.token) as client:
        args = submit_args(client)
        url = BASE + "/" + client.post(BASE, **args).json()["task_id"]
        assert "completed" in client.get(url + "/events").text
        assert client.get(url).json()["result"]["answer"] == "敏感结果"
        enterprise.access.grants.set_grant(enterprise.admin, enterprise.user, enterprise.library, enabled=False)
        assert client.get(url).status_code == client.post(BASE, **args).status_code == 403
        assert "敏感结果" not in client.get(url + "/events").text
