from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep

from langchain_core.messages import AIMessage, HumanMessage

BASE = "/api/v1/conversations"


def test_limits(web, enterprise):
    """流式和普通入口共享用户分钟限额。"""
    with web.client(enterprise.token, chat_rate=1) as c:
        url = f"{BASE}/{c.post(BASE).json()['id']}/messages"
        assert c.post(url, json={"question": "一"}).status_code == 200
        assert c.post(url + "/stream", json={"question": "二"}).status_code == 429


def test_two_apps(web, enterprise):
    """两个独立应用共用数据库，排队超时和重复提交不进入模型。"""
    entered, release = Event(), Event()

    def blocked(*args, **kwargs):
        """显式控制前一轮何时完成。"""
        entered.set()
        assert release.wait(10)
        return AIMessage(content="完成")

    web.invoke.side_effect = blocked
    with web.client(enterprise.token) as a, web.client(enterprise.token, queue_timeout=0.3) as b:
        url = f"{BASE}/{a.post(BASE).json()['id']}/messages"
        args = dict(json={"question": "同一问题"}, headers={"Idempotency-Key": "k"})
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(a.post, url, **args)
            try:
                assert entered.wait(5)
                assert b.post(url + "/stream", **args).status_code == 409
                assert b.post(url, json={"question": "排队"}).status_code == 504
                assert web.invoke.call_count == 1
            finally:
                release.set()
            assert first.result().status_code == 200
        assert b.post(url, **args).json() == first.result().json()
        assert len(b.get(url).json()) == 1


def test_timeout_late_commit(web, enterprise):
    """模型不响应取消时，先向客户端返回超时，线程结束后禁止迟到写入。"""
    release, entered = Event(), Event()

    def slow(*args, **kwargs):
        """模拟不支持协作取消的同步依赖。"""
        entered.set()
        release.wait(6)
        return AIMessage(content="不可保存")

    web.invoke.side_effect = slow
    with web.client(enterprise.token, chat_timeout=1) as c:
        url = f"{BASE}/{c.post(BASE).json()['id']}/messages"
        try:
            assert c.post(url, json={"question": "超时"}).status_code == 504
            assert entered.is_set() and c.app.state.services.scheduler.pending
        finally:
            release.set()
        end = monotonic() + 5
        while c.app.state.services.scheduler.pending and monotonic() < end:
            sleep(0.02)
        assert not c.app.state.services.scheduler.pending
        assert c.get(url).json() == []


def test_user_isolation(web, enterprise, employee_factory):
    """一名员工的阻塞请求不占满其他人的名额，同会话后续问题按顺序读取历史。"""
    from reportweave.domain.access import Role
    uid, token = employee_factory()
    enterprise.access.roles.set_role(enterprise.admin, uid, Role.EMPLOYEE, enabled=True)
    enterprise.access.grants.set_grant(enterprise.admin, uid, enterprise.library, enabled=True)
    release, entered = Event(), Event()

    def selective(messages, **kwargs):
        """只阻塞首问，其他用户立即返回。"""
        # 只判断当前用户消息，系统提示词和历史回答也可能含有“追问”一词。
        latest = next(m.content for m in reversed(messages) if isinstance(m, HumanMessage))
        if latest == "首问":
            entered.set()
            assert release.wait(10)
        return AIMessage(content="已回答")

    web.invoke.side_effect = selective
    with web.client(enterprise.token, capacity=2, user_parallel=1) as a, web.client(token, capacity=2) as b:
        url = f"{BASE}/{a.post(BASE).json()['id']}/messages"
        other = f"{BASE}/{b.post(BASE).json()['id']}/messages"
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(a.post, url, json={"question": "首问"})
            try:
                assert entered.wait(5)
                second = pool.submit(a.post, url, json={"question": "追问"})
                assert b.post(other, json={"question": "独立"}).status_code == 200
                assert not second.done()
            finally:
                release.set()
            assert first.result().status_code == second.result().status_code == 200
        assert [r["question"] for r in a.get(url).json()] == ["首问", "追问"]
        assert "首问" in str(web.invoke.call_args)
