from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage

from reportweave.agent.context.budget import ContextBudget
from reportweave.agent.memory.session import InMemorySessionStore
from reportweave.application.identity.authentication import Authentication
from reportweave.application.conversation.turn_execution import TurnExecutor
from reportweave.domain.access import AccessDenied, Role
from reportweave.domain.auth import AuthenticationError
from reportweave.rag.online.retrieval.hybrid import hybrid_retrieve


@pytest.fixture
def chat(enterprise):
    """真实应用、会话和工具链，替换外部模型、编码器与检索后端。"""
    e = enterprise
    model, search = Mock(), Mock(return_value=[])
    service = TurnExecutor(store=InMemorySessionStore(), documents=e.docs, model=model,
                          search_service=search, resolve_access=Mock(side_effect=AssertionError),
                          budget=ContextBudget(context_window=8000, reserved_output=500, safety_margin=100),
                          counter=Mock(is_estimated=True, count_request=Mock(return_value=50)),
                          is_deliverable=Mock(return_value=True))

    def ask(token=e.token):
        """同名会话由认证产生的用户 ID 隔离。"""
        return e.access.execute_authorized_turn(service, token, "查询营收", "same", lambda: e.manifest)

    return service, model.bind_tools.return_value.invoke, ask


def request(code):
    """构造模型请求，模型不能自行指定版本 ID。"""
    return AIMessage(content="", tool_calls=[dict(id="tc", name="search_report_content",
                     args=dict(stock_code=code, report_year=2024, query="营收"))])


def test_denied_tool_continues(chat, enterprise, employee_factory):
    """范围外年报只返回工具错误，不进入搜索，其他员工看不到本轮历史。"""
    service, invoke, ask = chat
    e = enterprise
    invoke.side_effect = [request("600519"), AIMessage(content="范围内不可用"), AIMessage(content="你好")]
    assert ask().answer == "范围内不可用"
    assert "forbidden" in invoke.call_args.args[0][-1].content
    service.search_service.assert_not_called()
    other, token = employee_factory()
    e.access.roles.set_role(e.admin, other, Role.EMPLOYEE, enabled=True)
    assert ask(token).answer == "你好"
    assert "范围内不可用" not in str(invoke.call_args)
    assert len(service.store.load(str(other), "same")) == 1
    assert len(service.store.load(str(e.user), "same")) == 1


@pytest.mark.parametrize("stage", ["before_tool", "after_tool", "delivery", "index"])
def test_withhold(chat, enterprise, stage):
    """在不同执行点撤权或更换索引，禁止返回候选和写记忆。"""
    service, invoke, ask = chat
    e = enterprise

    def revoke(*args, **kwargs):
        """改变真实数据库授权或检索器清单。"""
        if stage == "index":
            e.manifest = e.manifest.model_copy(update={"index_version_id": "next"})
        else:
            e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
        return [] if stage == "after_tool" else True

    def respond(*args):
        """在模型返回工具调用前模拟管理员撤权。"""
        revoke()
        return request("000858")

    if stage == "before_tool":
        invoke.side_effect = respond
    elif stage == "after_tool":
        invoke.return_value = request("000858")
        service.search_service.side_effect = revoke
    else:
        invoke.return_value = AIMessage(content="不可交付")
        service.is_deliverable.side_effect = revoke
    with pytest.raises(AccessDenied):
        ask()
    assert not service.store.load(str(e.user), "same")
    assert invoke.call_count == 1
    if stage == "before_tool":
        service.search_service.assert_not_called()


def test_logout_in_queue(chat, enterprise, access_db):
    """模拟进入会话队列后退出，出队不得调用模型。"""
    from contextlib import contextmanager
    service, invoke, ask = chat

    @contextmanager
    def queue(*args):
        """在授予队列执行权之前撤销当前登录。"""
        Authentication(access_db).logout(enterprise.token)
        yield

    service.coordinator.acquire = queue
    with pytest.raises(AuthenticationError):
        ask()
    invoke.assert_not_called()


def test_both_filters(chat):
    """模拟越权块得分更高，检查两路在截取候选前收到同一个合法版本。"""
    service, invoke, ask = chat
    invoke.side_effect = [request("000858"), AIMessage(content="已查")]
    filters = []
    returned = []

    def backend(*args, **kwargs):
        """按下推的版本过滤再执行 Top 1。"""
        version = kwargs["filters"].document_version_id
        filters.append(version)
        return [SimpleNamespace(chunk_id=d, score=v) for d, v in (("b", 1), ("a", 0.5))
                if d == version][:kwargs["limit"]]

    def search(**kwargs):
        """使用真实混合召回实现，替换外部存储。"""
        store = SimpleNamespace(search=backend)
        hits = hybrid_retrieve(SimpleNamespace(lexical_tokens=["营收"], semantic_query="营收"),
                               kwargs["document_version_id"], fts=store, vectors=store,
                               embedder=Mock(embed=Mock(return_value=[[1.0]])), limit=1)
        returned.extend(hit.chunk_id for hit in hits)
        return []

    service.search_service.side_effect = search
    ask()
    assert filters == ["a", "a"]
    assert returned == ["a", "a"]


def test_history_after_revocation(chat, enterprise):
    """同一身份后续追问时，已失权来源的回答不再送入模型。"""
    service, invoke, ask = chat
    e = enterprise
    invoke.side_effect = [request("000858"), AIMessage(content="旧的受限答案"), AIMessage(content="无资料")]
    assert ask().answer == "旧的受限答案"
    assert service.store.load(str(e.user), "same")[0].document_version_ids == {"a"}
    e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
    assert ask().answer == "无资料"
    assert "旧的受限答案" not in str(invoke.call_args)


def test_revoke_while_parallel_candidate_is_running(chat, enterprise):
    """第二项先完成并触发真实撤权，未确认的两项都不得用于生成或交付。"""
    from threading import Barrier, Event
    from reportweave.rag.online.resources import authorized
    service, invoke, ask = chat
    service.policy = service.policy.model_copy(update={"parallel_reads": True})
    service.search_service.parallel_safe = True
    start = Barrier(2)
    revoked = Event()
    e = enterprise

    def lookup(**kw):
        assert authorized.get().caller == str(e.user)
        start.wait(3)
        if kw["query"] == "利润":
            e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
            revoked.set()
        else:
            assert revoked.wait(4)
        return ()

    service.search_service.side_effect = lookup
    invoke.return_value = AIMessage(content="", tool_calls=[
        dict(id=str(i), name="search_report_content", args=dict(stock_code="000858", report_year=2024, query=q))
        for i, q in enumerate(("营收", "利润"))])
    with pytest.raises(AccessDenied):
        ask()
    assert not start.broken and revoked.is_set() and invoke.call_count == 1
    assert not service.store.load(str(e.user), "same") and authorized.get() is None
