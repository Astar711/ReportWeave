from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from reportweave.agent.context.budget import ContextBudget
from reportweave.application.conversation.turn_execution import TurnExecutor, SessionCoordinator
from reportweave.interfaces.api.app import create_app
from reportweave.interfaces.api.lifespan import Services
from reportweave.interfaces.api.settings import ApiSettings


@pytest.fixture
def web(enterprise, access_db):
    """应用实例可重启，业务数据和真实授权留在隔离库。"""
    e = enterprise
    model, search = Mock(), Mock(return_value=[])
    invoke = model.bind_tools.return_value.invoke
    invoke.return_value = AIMessage(content="回答")
    state = SimpleNamespace(closed=0, invoke=invoke, probe=Mock(), search=search, deliver=Mock(return_value=True))

    @contextmanager
    def provider():
        """替换外部模型和检索组件，保留 HTTP、Agent 与数据库。"""
        coordinator = SessionCoordinator()

        def factory(store):
            """若尝试调用演示权限解析器则测试失败。"""
            return TurnExecutor(store=store, documents=e.docs, model=model, search_service=search,
                               resolve_access=Mock(side_effect=AssertionError), coordinator=coordinator,
                               budget=ContextBudget(context_window=8000, reserved_output=500, safety_margin=100),
                               counter=Mock(is_estimated=True, count_request=Mock(return_value=50)),
                               is_deliverable=state.deliver, verifier=getattr(state, "verifier", None))
        try:
            yield Services(access_db, e.docs, lambda: e.manifest, factory, state.probe)
        finally:
            state.closed += 1

    def client(token=None, limit=10, **limits):
        """模拟同源 HTTPS 浏览器，每个客户端独立 Cookie。"""
        origin = "https://testserver"
        app = create_app(provider, ApiSettings(origin, limit, **limits))
        c = TestClient(app, base_url=origin, headers={"Origin": origin, "X-Requested-With": "ReportWeave"})
        if token:
            c.cookies.set("rw_session", token)
        return c

    state.client = client
    return state
