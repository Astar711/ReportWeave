"""显式启用的付费联调。仅使用临时库、公开年报与固定问题。"""

import os
import json
import socket
import subprocess
import time
from decimal import Decimal
from threading import Thread
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from reportweave.domain.access import Role
from reportweave.application.verification.verifier import Review
from reportweave.application.conversation.turn_execution import TurnExecutor
from reportweave.infrastructure.deepseek import DeepSeekChat
from reportweave.interfaces.api.app import create_app
from reportweave.interfaces.api.settings import ApiSettings


@pytest.mark.skipif(os.getenv("RW_DEEPSEEK_JOURNEY") != "1", reason="显式启用真实模型与 Chrome 联调")
def test_journey(access_db, root_admin, employee_factory, monkeypatch):
    """生产依赖与本机 HTTP 服务，登录、授权、任务和回放均走真实接口。"""
    monkeypatch.setenv("RW_DB_NAME", access_db.engine.url.database)
    calls = []
    request = DeepSeekChat._request

    def trace(self, messages, stage, **kwargs):
        """只采集调用元数据，不保存请求体、密钥或登录凭证。"""
        try:
            return request(self, messages, stage, **kwargs)
        finally:
            calls.append(dict(self.calls[-1]))

    monkeypatch.setattr(DeepSeekChat, "_request", trace)
    review = Review.__call__
    execute = TurnExecutor.execute_turn

    def inspect(self, run):
        """记录确定性校验与模型评审拒绝的具体原因，不改变结果。"""
        decision = review(self, run)
        if decision.issues:
            print("ISSUES", [(i.code, i.message[:140]) for i in decision.issues[:4]], flush=True)
            try:
                candidate = json.loads(run.answer.strip().removeprefix("```json").removesuffix("```"))
                print("LINKS", [f.get("id") for f in candidate.get("facts", [])],
                      candidate.get("table"), candidate.get("chart"), candidate.get("unavailable"), flush=True)
            except (ValueError, TypeError, AttributeError):
                pass
        return decision

    def trace_turn(self, *args, **kwargs):
        """区分模型调用失败、预算耗尽与证据校验失败。"""
        try:
            result = execute(self, *args, **kwargs)
        except Exception as exc:
            print("TURN_ERROR", type(exc).__name__, flush=True)
            raise
        state = result.state
        print("TURN", state.status, state.stop_reason, state.tool_calls, state.repairs, flush=True)
        return result

    monkeypatch.setattr(Review, "__call__", inspect)
    monkeypatch.setattr(TurnExecutor, "execute_turn", trace_turn)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_app(settings=ApiSettings(origin=origin))
        app.mount("/assets", StaticFiles(directory="web/dist/assets"))

        @app.get("/{path:path}")
        def frontend(path: str):
            """本地托管工作台，兼容深链接刷新。"""
            return FileResponse("web/dist/index.html")

        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(1200):
                if server.started or not thread.is_alive():
                    break
                time.sleep(.1)
            assert server.started
            services = app.state.services
            assert services.db.engine.url.database == access_db.engine.url.database
            headers = {"Origin": origin, "X-Requested-With": "ReportWeave"}
            with httpx.Client(base_url=origin + "/api/v1/", headers=headers, timeout=155) as client:
                run_cases(client, services, root_admin[1], employee_factory, origin)
        finally:
            server.should_exit = True
            thread.join(45)
            print("USAGE", len(calls), sorted({c.get("model") or "unknown" for c in calls}),
                  sum(c.get("input_tokens") or 0 for c in calls), sum(c.get("output_tokens") or 0 for c in calls),
                  [c.get("status") for c in calls if c.get("status") != 200], flush=True)


def run_cases(c, services, admin, factory, origin):
    """逐题记录失败，保留后续场景的检验机会。"""
    errors = []
    manager, operator = factory()
    services.access.roles.set_role(admin, manager, Role.KNOWLEDGE_ADMIN, enabled=True)
    c.cookies.set("rw_session", admin)
    name = uuid4().hex
    user = c.post("admin/users", json=dict(username=name, display_name="联调员工",
                                          password="temporary-test-password")).raise_for_status().json()["id"]
    assert c.put(f"admin/users/{user}/roles/employee").status_code == 204
    libs = {}
    versions = {}
    for item in services.reports.manifest().inputs:
        version = item.document_version_id
        meta = services.reports.documents.get_version(version).identity
        code = meta.stock_code
        if code not in libs:
            libs[code] = services.kb.create(operator, code).id
            assert c.put(f"admin/users/{user}/grants/{libs[code]}").status_code == 204
        services.kb.add_document(operator, libs[code], version)
        versions[version] = (code, meta.report_year)
    c.cookies.clear()
    auth = dict(username=name, password="temporary-test-password")
    assert c.post("auth/login", json=auth).raise_for_status().json()["must_change_password"]
    assert c.get("reports").status_code == 403
    auth["password"] = "updated-test-password"
    assert c.post("auth/change-password", json=dict(old_password="temporary-test-password",
                                                   password=auth["password"])).status_code == 204
    c.post("auth/login", json=auth).raise_for_status()
    assert len(c.get("reports").json()) == 6 and c.get("admin/users").status_code == 403
    assert c.post("conversations", headers={"Origin": "https://example.invalid"}).status_code == 403
    print("LOGIN_OK", flush=True)

    def ask(label, question, conv=None):
        """提交幂等任务并确认重复受理不会创建第二份任务。"""
        conv = conv or c.post("conversations").raise_for_status().json()["id"]
        body = dict(conversation_id=conv, question=question)
        headers = {"Idempotency-Key": uuid4().hex}
        start = time.monotonic()
        task = c.post("chat-tasks", json=body, headers=headers).raise_for_status().json()["task_id"]
        assert c.post("chat-tasks", json=body, headers=headers).json()["task_id"] == task
        return label, conv, "chat-tasks/" + task, start

    def finish(job, expected=(), growth=False):
        """检查游标续订、历史一致性、原页、金额与来源。"""
        label, conv, path, start = job
        stream = c.get(path + "/events").raise_for_status().text
        view = c.get(path).raise_for_status().json()
        result = view["result"] or {}
        facts = result.get("facts", [])
        rows = [(versions[f["citation"]["document_version_id"]][0], f["year"], f["metric"], f["value"],
                 f["unit"], f["citation"]["pdf_page"]) for f in facts]
        print("CASE", label, round(time.monotonic()-start, 1), view["status"], result.get("status"),
              rows, result.get("computation_records"), str(result.get("answer"))[:270],
              "citations", len(result.get("citations", [])), flush=True)
        if view["status"] != "completed" or "event: end" not in stream:
            errors.append(label + ":terminal")
            assert c.get(f"conversations/{conv}/messages").json() == [] or label == "follow"
            return
        replay = c.get(path + "/events?after=1").raise_for_status().text
        assert "id: 1\n" not in replay and "event: end" in replay
        history = c.get(f"conversations/{conv}/messages").raise_for_status().json()
        assert any(all(turn.get(k) == v for k, v in result.items()) for turn in history)
        for ref in result["citations"]:
            url = f"reports/{ref['document_version_id']}/pages/{ref['pdf_page']}"
            assert c.get(url).content.startswith(b"\x89PNG")
        metric = {"latest":"营业成本", "cash":"经营活动产生的现金流量净额"}.get(label, "营业收入")
        for code, year, amount in expected:
            if not any(a == code and b == year and m == metric and Decimal(d) == Decimal(amount) and u == "元"
                       for a, b, m, d, u, _ in rows):
                errors.append(label + ":amount")
        if label in ("risk", "qualitative") and not result["citations"]:
            errors.append(label + ":no citations")
        if label in ("compare", "difference") and not any(
                r["operation"] == "difference" and Decimal(r["result"]) == Decimal("81723973953.64")
                for r in result["computation_records"]):
            errors.append(label + ":difference")
        if label in ("chart","plot") and not result["point_sources"]:
            errors.append(label + ":points")
        if label == "one_report" and not any(r["operation"] == "growth" and Decimal(r["result"]) == Decimal("15.71")
                                               for r in result["computation_records"]):
            errors.append(label + ":growth")
        if label in ("chart", "compare", "table", "growth") and len(result["table"]) != 2:
            errors.append(label + ":table")
        if growth:
            records = result["computation_records"]
            if not (result["table"] and len(result["point_sources"]) == 2 and any(
                    r["operation"] == "growth" and Decimal(r["result"]) == Decimal("15.71") for r in records)):
                errors.append(label + ":growth/chart")
        return result

    m24 = ("600519", 2024, "170899152276.34")
    m23 = ("600519", 2023, "147693604994.14")
    w24 = ("000858", 2024, "89175178322.70")
    if os.getenv("RW_JOURNEY_CONTROL") == "1":
        finish(ask("difference", "贵州茅台2024年合并利润表营业收入比五粮液2024年合并利润表营业收入多多少元？请计算差额并注明出处。"), [m24,w24])
        finish(ask("plot", "用折线图展示贵州茅台2024年年报合并利润表中的2023年、2024年营业收入，单位元。"), [m23,m24])
        finish(ask("m23", "查贵州茅台2023年年报合并利润表的营业收入，单位元，注明出处。"), [m23])
        # 先看到任务进入执行，再撤销唯一资料路径，最终不能交付已撤权内容。
        job = ask("mid_revoke", "请查五粮液2024年合并利润表营业收入，单位元。")
        for _ in range(100):
            if c.get(job[2]).json()["status"] == "running":
                break
            time.sleep(.05)
        else:
            pytest.fail("未观察到执行中状态")
        services.access.grants.set_grant(admin, user, libs["000858"], enabled=False)
        c.get(job[2]+"/events")
        # 恢复授权后再查，排除仅被历史过滤隐藏的越权写入。
        for _ in range(260):
            view = c.get(job[2])
            if view.status_code == 200 and view.json()["status"] in ("failed","cancelled","timed_out","completed"):
                break
            time.sleep(.5)
        services.access.grants.set_grant(admin, user, libs["000858"], enabled=True)
        state = c.get(job[2]).raise_for_status().json()
        print("MID_REVOKE", state["status"], flush=True)
        assert state["status"] in ("failed", "cancelled") and state["result"] is None
        assert c.get(f"conversations/{job[1]}/messages").json() == []
        assert not errors
        return
    if os.getenv("RW_JOURNEY_UI") == "1":
        for mode in ("plain", "table", "growth"):
            result = subprocess.run(["node", "web/tests/deepseek.mjs", origin, name, mode], timeout=165)
            if result.returncode:
                errors.append(mode)
        finish(ask("compare", "贵州茅台和五粮液2024年合并利润表中的营业收入分别是多少元？请用表格列出并计算前者减去后者的差额。"), [m24,w24])
        finish(ask("growth", "请分别从贵州茅台2023年和2024年年报的合并利润表提取当年营业收入（元），用表格和折线图展示，并计算2024年相对2023年的增长率。"), [m23,m24], True)
        finish(ask("risk", "根据五粮液2024年年报，简述公司面临的两项风险，给出原文依据。"))
        finish(ask("w23", "五粮液2023年合并利润表营业收入是多少元？请给出原文出处。"), [("000858",2023,"83272067317.19")])
        finish(ask("w25", "五粮液2025年合并利润表营业收入是多少元？请给出原文出处。"), [("000858",2025,"40528509770.23")])
        assert not errors
        return
    if os.getenv("RW_JOURNEY_DIAG") == "1":
        finish(ask("growth", "请分别从贵州茅台2023年和2024年年报的合并利润表提取当年营业收入（元），用表格和折线图展示，并计算2024年相对2023年的增长率。"), [m23, m24], True)
        finish(ask("compare", "贵州茅台和五粮液2024年合并利润表中的营业收入分别是多少元？请用表格列出并计算前者减去后者的差额。"), [m24, w24])
        finish(ask("chart", "请用柱状图和表格展示贵州茅台2024年年报合并利润表的2023和2024两个年度的营业收入，单位元，无需计算。"), [m23,m24])
        finish(ask("table", "请列出五粮液与贵州茅台各自2024年年报合并利润表中的营业收入（元），只列出两行表格，不计算。"), [m24,w24])
        finish(ask("one_report", "仅依据贵州茅台2024年年报中的合并利润表，计算2024年度营业收入相对表中2023年度营业收入的增长率。"), [m23,m24])
        cancel = ask("cancel", "五粮液2023年营业收入是多少？")
        c.post(cancel[2]+"/cancel").raise_for_status()
        assert "event: end" in c.get(cancel[2]+"/events").text
        assert c.get(cancel[2]).json()["status"] == "cancelled"
        assert c.get(f"conversations/{cancel[1]}/messages").json()==[]
        print("CANCEL_OK", errors, flush=True)
        assert not errors
        return
    first = ask("single", "贵州茅台2024年合并利润表的营业收入是多少元？请给出年报原文引用。")
    cash = ask("cash", "五粮液2024年合并现金流量表中经营活动产生的现金流量净额是多少元？")
    finish(first, [m24])
    finish(cash, [("000858", 2024, "33939755192.78")])
    finish(ask("follow", "那上一年呢？", first[1]), [m23])
    finish(ask("growth", "请分别从贵州茅台2023年和2024年年报的合并利润表提取当年营业收入（元），用表格和折线图展示，并计算2024年相对2023年的增长率。"), [m23, m24], True)
    mixed = ask("compare", "贵州茅台和五粮液2024年合并利润表中的营业收入分别是多少元？请用表格列出并计算前者减去后者的差额。")
    finish(mixed, [m24, w24])
    finish(ask("latest", "贵州茅台2025年合并利润表营业成本是多少元？请注明出处。"),
           [("600519", 2025, "14892277570.91")])
    finish(ask("qualitative", "根据五粮液2024年年报，简述公司面临的两项风险，给出原文依据。"))
    unavailable = finish(ask("missing", "贵州茅台2030年年报的营业收入是多少元？没有资料请明确说明。"))
    if unavailable and unavailable["facts"]:
        errors.append("unexpected future facts")
    if os.getenv("RW_JOURNEY_BROWSER") == "1":
        browser = subprocess.run(["node", "web/tests/deepseek.mjs", origin, name], timeout=175)
        if browser.returncode:
            errors.append("browser")
    # 相同角色的第二个账号也不能读取第一人的任务。
    other, token = factory()
    services.access.roles.set_role(admin, other, Role.EMPLOYEE, enabled=True)
    with httpx.Client(base_url=origin + "/api/v1/", cookies={"rw_session":token}) as second:
        assert second.get(first[2]).status_code in (403, 404)
        assert second.get(f"conversations/{first[1]}/messages").status_code in (403, 404)
    services.access.grants.set_grant(admin, user, libs["000858"], enabled=False)
    assert len(c.get("reports").json()) == 3
    assert c.get(f"conversations/{mixed[1]}/messages").json() == []
    assert c.get(cash[2]).status_code == 403
    assert c.get(first[2]).status_code == 200
    version = next(k for k,v in versions.items() if v == ("000858", 2024))
    assert c.get(f"reports/{version}/pages/60").status_code == 404
    print("REVOKE_OK", flush=True)
    denied = finish(ask("revoked", "请查询五粮液2024年合并利润表中的营业收入，单位元。"))
    if denied and (denied["facts"] or "89175178322" in denied["answer"].replace(",", "")):
        errors.append("unexpected revoked data")
    assert c.post("auth/logout").status_code == 204 and c.get("reports").status_code == 401
    print("RESULT", errors, flush=True)
    assert not errors
