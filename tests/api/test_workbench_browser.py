"""使用本机浏览器测试打包后的工作台和真实 HTTP 边界。"""

import os
from datetime import UTC, datetime
from hashlib import sha256

import pymupdf
import socket
import subprocess
from pathlib import Path
from threading import Thread
from time import sleep
from uuid import uuid4

import pytest
import uvicorn
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import AIMessage

from reportweave.application.identity.user_management import UserManagement
from reportweave.domain.access import Role
from reportweave.interfaces.api.settings import ApiSettings
from reportweave.infrastructure.database.models.conversations import Conversation, ConversationTurn


@pytest.mark.skipif(os.getenv("RW_BROWSER_TEST") != "1", reason="需本地 Chrome 及已构建的 web/dist")
def test_browser(web, enterprise, access_db, tmp_path, request):
    """仅在隔离库创建员工，模型延迟确保刷新发生于运行中。"""
    name = uuid4().hex
    user = UserManagement(access_db).create_user(name, "测试员工", "temporary-test-password")
    enterprise.access.roles.set_role(enterprise.admin, user.id, Role.EMPLOYEE, enabled=True)
    for role in (Role.SYSTEM_ADMIN, Role.KNOWLEDGE_ADMIN):
        enterprise.access.roles.set_role(enterprise.admin, user.id, role, enabled=True)
    def release_admin():
        """测试库跨用例共享，恢复仅有一名系统管理员的初始条件。"""
        enterprise.access.roles.set_role(enterprise.admin, user.id, Role.SYSTEM_ADMIN, enabled=False)

    request.addfinalizer(release_admin)
    enterprise.access.grants.set_grant(enterprise.admin, user.id, enterprise.library, enabled=True)

    # 预置真实渲染的两页 PDF 和一条跨年度历史事实，金额出现于第二页。
    doc = enterprise.versions["a"]
    doc.archive_path = tmp_path / "annual.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page().insert_text((80, 80), "Revenue 2023: 123.45")
        pdf.save(doc.archive_path)
    doc.sha256 = sha256(doc.archive_path.read_bytes()).hexdigest()
    citation = dict(document_version_id="a", chunk_id="table-1", pdf_page=2, quote="Revenue 2023: 123.45")
    fact = dict(id="revenue", year=2023, metric="营业收入", unit="元", value="123.45", basis="合并", citation=citation)
    # 表格仅展示一个事实，派生点必须仍能取回未在表格中的基期。
    previous = dict(fact, id="base", year=2022, value="100")
    delivery = dict(table=[fact], citations=[citation], facts=[fact, previous],
                    computation_records=[dict(id="g", operation="growth", operand_fact_ids=["revenue", "base"],
                                              base_value="100", result="23.45", unit="%")],
                    chart=dict(xAxis={"data": ["2022", "2023"]}, yAxis={"name": "元"},
                               series=[dict(name="营业收入", type="line", data=["100", "123.45"]),
                                       dict(name="增长率", type="bar", unit="%", categories=["2023 对比 2022"],
                                            data=["23.45"])]),
                    point_sources=[[dict(kind="fact", id="base"), dict(kind="fact", id="revenue")],
                                   [dict(kind="calculation", id="g")]])
    with access_db.sessions.begin() as session:
        conv = Conversation(user_id=user.id, title="原页核对")
        session.add(conv)
        session.flush()
        for i in range(21):
            session.add(ConversationTurn(conversation_id=conv.id, run_id=uuid4().hex, question=f"样本问题 {i}",
                         answer=f"样本回答 {i}", index_version_id="idx", document_version_ids=["a"],
                         evidence_refs=[], delivery=delivery if i == 20 else {},
                         created_at=datetime.now(UTC)))

    def delayed(*args, **kwargs):
        """同步调用未返回前用户可以断开订阅或申请取消。"""
        sleep(3)
        return AIMessage(content="**浏览器联调成功**\n\n- 正文排版\n- 原页引用")

    web.invoke.side_effect = delayed
    app = web.client().app
    dist = Path("web/dist")
    app.mount("/assets", StaticFiles(directory=dist / "assets"))

    @app.get("/{path:path}")
    def index(path: str):
        """工作台深链接回退至同一入口。"""
        return FileResponse(dist / "index.html")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app.state.settings = ApiSettings(origin=origin)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            subprocess.run(["node", "web/tests/browser.mjs", origin, name], check=True, timeout=60)
            assert web.invoke.call_count == 3
        finally:
            server.should_exit = True
            thread.join(10)
