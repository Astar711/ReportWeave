"""可选本地联调，不加载外部生成模型，不发送年报到外网。"""

import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from reportweave.agent.context.budget import ContextBudget
from reportweave.application.conversation.turn_execution import TurnExecutor
from reportweave.application.identity.user_management import UserManagement
from reportweave.domain.access import Role
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.interfaces.api.app import create_app
from reportweave.interfaces.api.lifespan import Services
from reportweave.interfaces.cli import _load_config
from reportweave.interfaces.runtime import search_runtime


@pytest.mark.skipif(os.getenv("RW_LOCAL_STACK") != "1", reason="需本地 BGE、Qdrant 与已发布的年报索引")
def test_local_stack(access_db, root_admin, employee_factory):
    """从真实改密登录到授权检索、SSE、重放、撤权和退出。"""
    cfg = _load_config(Path("configs/ingest.toml"))
    docs = DocumentStore(cfg.database_path, cfg.archive_directory, read_only=True)
    model, hits = Mock(), []
    model.bind_tools.return_value.invoke.side_effect = [
        AIMessage(content="", tool_calls=[dict(id="lookup", name="search_report_content",
                  args=dict(stock_code="600519", report_year=2024, query="合并利润表 营业收入"))]),
        AIMessage(content="已完成检索")]

    @contextmanager
    def provider():
        """真实检索组件与隔离业务库共用发布清单。"""
        with search_runtime() as (search, manifest):
            def capture(**kwargs):
                """记录本地命中用于验证授权范围。"""
                result = search(**kwargs)
                hits.extend(result)
                return result

            def factory(store):
                """固定模型行为以复现工具调用，业务核验另由单元测试覆盖。"""
                return TurnExecutor(store=store, documents=docs, model=model, search_service=capture,
                                   resolve_access=Mock(side_effect=AssertionError),
                                   budget=ContextBudget(context_window=32000, reserved_output=500, safety_margin=100),
                                   counter=Mock(is_estimated=True, count_request=Mock(return_value=50)),
                                   is_deliverable=lambda *_: True)

            yield Services(access_db, docs, lambda: manifest, factory, search.vectors.validate_collection)

    app = create_app(provider)
    origin = "http://127.0.0.1:8000"
    with TestClient(app, base_url=origin, headers={"Origin": origin, "X-Requested-With": "ReportWeave"}) as c:
        services = app.state.services
        admin = root_admin[1]
        manager, operator = employee_factory()
        name = uuid4().hex
        user = UserManagement(access_db).create_user(name, "本地联调", "initial-local-password")
        services.access.roles.set_role(admin, manager, Role.KNOWLEDGE_ADMIN, enabled=True)
        services.access.roles.set_role(admin, user.id, Role.EMPLOYEE, enabled=True)
        library = services.kb.create(operator, "本地检索").id
        for item in services.reports.manifest().inputs:
            version = docs.get_version(item.document_version_id)
            if version.identity.stock_code == "600519" and version.identity.report_year == 2024:
                version_id = item.document_version_id
                services.kb.add_document(operator, library, version_id)
        services.access.grants.set_grant(admin, user.id, library, enabled=True)
        auth = "/api/v1/auth/"
        assert c.post(auth + "login", json=dict(username=name, password="initial-local-password")).status_code == 200
        assert c.post(auth + "change-password", json=dict(old_password="initial-local-password",
                                                         password="updated-local-password")).status_code == 204
        assert c.post(auth + "login", json=dict(username=name, password="updated-local-password")).status_code == 200
        base = "/api/v1/conversations"
        url = f"{base}/{c.post(base).json()['id']}/messages"
        args = dict(json={"question": "查贵州茅台2024年合并利润表营业收入"}, headers={"Idempotency-Key": "local"})
        assert "event: final" in c.post(url + "/stream", **args).text
        assert hits and all(hit.document_version_id == version_id for hit in hits)
        assert c.post(url, **args).json()["run_id"] == c.get(url).json()[0]["run_id"]
        assert len(c.get(url).json()) == 1
        # 独立任务也必须用同一授权范围完成真实检索，刷新不再调用模型。
        hits.clear()
        model.bind_tools.return_value.invoke.side_effect = [
            AIMessage(content="", tool_calls=[dict(id="lookup2", name="search_report_content",
                      args=dict(stock_code="600519", report_year=2024, query="合并利润表 营业收入"))]),
            AIMessage(content="后台检索完成")]
        conv = c.post(base).json()["id"]
        tasks = "/api/v1/chat-tasks"
        task = c.post(tasks, json=dict(conversation_id=conv, **args["json"]), headers=args["headers"]).json()
        detail = tasks + "/" + task["task_id"]
        assert "event: end" in c.get(detail + "/events").text
        assert hits and all(hit.document_version_id == version_id for hit in hits)
        assert c.get(tasks, params={"conversation_id": conv}).json()["result"]["answer"] == "后台检索完成"
        services.access.grants.set_grant(admin, user.id, library, enabled=False)
        assert c.get(detail).status_code == 403
        assert c.get(url).json() == [] and c.post(url, **args).status_code == 403
        assert c.post(auth + "logout").status_code == 204
        assert c.get(url).status_code == 401
