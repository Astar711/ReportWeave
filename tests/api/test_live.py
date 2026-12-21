"""显式启用的真实模型冒烟，仅使用临时用户与已发布的公开年报。"""

import json
import os

import pytest
from fastapi.testclient import TestClient

from reportweave.domain.access import Role
from reportweave.interfaces.api.app import create_app


@pytest.mark.skipif(os.getenv("RW_LIVE_API") != "1", reason="需显式启用本地 CUDA 和真实模型调用")
def test_real_question(access_db, root_admin, employee_factory, monkeypatch):
    """绑定隔离业务库，真实加载检索器、模型、核验器与原页。"""
    monkeypatch.setenv("RW_DB_NAME", access_db.engine.url.database)
    from reportweave.application.conversation.turn_execution import TurnExecutor
    from reportweave.infrastructure.deepseek import DeepSeekChat
    calls = []
    original = DeepSeekChat._request
    chat = TurnExecutor.execute_turn

    def trace(self, messages, stage, **kwargs):
        """只保留外部请求阶段与 HTTP 结果。"""
        try:
            return original(self, messages, stage, **kwargs)
        finally:
            calls.append((stage, self.calls[-1].get("status")))

    def record(self, *args, **kwargs):
        """失败时区分模型、工具和交付核验阶段。"""
        result = chat(self, *args, **kwargs)
        calls.append((result.state.status, result.state.stop_reason, result.state.tool_calls))
        return result

    monkeypatch.setattr(DeepSeekChat, "_request", trace)
    monkeypatch.setattr(TurnExecutor, "execute_turn", record)
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    headers={"Origin": "http://127.0.0.1:8000", "X-Requested-With": "ReportWeave"}) as client:
        services = app.state.services
        assert services.db.engine.url.database == access_db.engine.url.database
        admin = root_admin[1]
        manager, operator = employee_factory()
        user, token = employee_factory()
        services.access.roles.set_role(admin, manager, Role.KNOWLEDGE_ADMIN, enabled=True)
        services.access.roles.set_role(admin, user, Role.EMPLOYEE, enabled=True)
        key = services.kb.create(operator, "真实检索验收").id
        for item in services.reports.manifest().inputs:
            version = services.reports.documents.get_version(item.document_version_id)
            if version.identity.stock_code == "600519" and version.identity.report_year == 2024:
                services.kb.add_document(operator, key, item.document_version_id)
        services.access.grants.set_grant(admin, user, key, enabled=True)
        client.cookies.set("rw_session", token)
        assert client.get("/api/v1/reports").json()
        conv = client.post("/api/v1/conversations").json()["id"]
        url = f"/api/v1/conversations/{conv}/messages"
        args = dict(json={"question": "贵州茅台2024年合并利润表的营业收入是多少元？请给出原文引用。"},
                    headers={"Idempotency-Key": "live-report"})
        response = client.post(url + "/stream", **args)
        assert response.status_code == 200 and "event: final" in response.text, calls
        data = json.loads(response.text.split("event: final\ndata: ")[1])
        # 同一幂等键经普通入口重放，避免再次调用真实模型。
        count = len(calls)
        assert client.post(url, **args).json() == data and len(calls) == count
        assert data["citations"] and data["status"] == "completed"
        ref = data["citations"][0]
        path = f"/api/v1/reports/{ref['document_version_id']}/pages/{ref['pdf_page']}"
        assert client.get(path).content.startswith(b"\x89PNG")
        assert client.get(url).json()[0]["citations"] == data["citations"]
