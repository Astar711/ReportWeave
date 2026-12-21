from langchain_core.messages import AIMessage
from sqlalchemy.exc import SQLAlchemyError

from reportweave.domain.access import Role
from reportweave.infrastructure.database.repositories.conversation_turns import TurnRepository

BASE = "/api/v1/conversations"


def search():
    """让模型实际使用授权版本，空召回也应登记来源。"""
    return AIMessage(content="", tool_calls=[dict(id="call", name="search_report_content",
                     args=dict(stock_code="000858", report_year=2024, query="营收"))])


def test_restart(web, enterprise, employee_factory):
    """跨应用实例恢复历史，同名标题不导致跨员工可见。"""
    e = enterprise
    uid, token = employee_factory()
    e.access.roles.set_role(e.admin, uid, Role.EMPLOYEE, enabled=True)
    with web.client(e.token) as c:
        key = c.post(BASE).json()["id"]
        url = f"{BASE}/{key}/messages"
        assert c.post(url, json={"question": "问题", "caller_id": str(uid)}).status_code == 422
        assert c.post(url, json={"question": "初次提问"}).json()["answer"] == "回答"
    with web.client(e.token) as c, web.client(token) as other:
        assert c.get(BASE).json()[0]["id"] == key
        assert c.get(url).json()[0]["question"] == "初次提问"
        assert other.get(url).status_code == 404
        assert other.post(url, json={"question": "越权"}).status_code == 404
        assert other.get(BASE).json() == []
        assert c.post(url, json={"question": "继续"}).status_code == 200
        assert "初次提问" in str(web.invoke.call_args)
        assert c.get(url + "?limit=1").json()[0]["question"] == "继续"


def test_history_revocation(web, enterprise):
    """撤权后历史与模型上下文均不得留下旧答案。"""
    e = enterprise
    web.invoke.side_effect = [search(), AIMessage(content="不应泄露"), AIMessage(content="继续")]
    with web.client(e.token) as c:
        url = BASE + "/" + c.post(BASE).json()["id"] + "/messages"
        assert c.post(url, json={"question": "查营收"}).status_code == 200
        assert c.get(url).json()[0]["answer"] == "不应泄露"
        e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
        assert c.get(url).json() == []
        assert c.post(url, json={"question": "追问"}).status_code == 200
        assert "不应泄露" not in str(web.invoke.call_args)


def test_commit_failure(web, enterprise, monkeypatch):
    """写入已 flush 后模拟异常，不得返回成功或留下历史。"""
    original = TurnRepository.append

    def fail(*args):
        """模拟事务失败。"""
        original(*args)
        raise SQLAlchemyError("private")

    monkeypatch.setattr(TurnRepository, "append", fail)
    with web.client(enterprise.token) as c:
        url = BASE + "/" + c.post(BASE).json()["id"] + "/messages"
        response = c.post(url, json={"question": "测试"})
        assert response.status_code == 503 and "private" not in response.text
        assert c.get(url).json() == []


def test_revoke_before_commit(web, enterprise):
    """核验期间撤权，中止交付。"""
    e = enterprise

    def revoke(*args):
        """管理写入独立提交。"""
        e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
        return True

    web.deliver.side_effect = revoke
    with web.client(e.token) as c:
        url = BASE + "/" + c.post(BASE).json()["id"] + "/messages"
        assert c.post(url, json={"question": "测试"}).status_code == 403
        assert not c.get(url).json()
