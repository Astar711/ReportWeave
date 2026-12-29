"""隔离 PostgreSQL，验收后台任务、诊断与评估联动。"""
import os
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from reportweave.application.verification.judge import ModelJudge
from reportweave.application.verification.verifier import DefaultAnswerVerifier
from reportweave.infrastructure.database.models.jobs import JobRecord
from reportweave.infrastructure.database.repositories.conversation_turns import TurnRepository
from reportweave.observability import tracing as obs
from scripts.trace_cases import compare, export_case, run_case

BASE = "/api/v1/chat-tasks"


def submit_analysis(text):
    """按现行增量交付协议推进到评审，避免被格式校验提前拦截。"""
    return AIMessage(content="", tool_calls=[dict(id=uuid4().hex, name="submit_answer",
                                                  args={"analysis": text})])


@pytest.fixture
def traces(monkeypatch):
    """每个测试独占采集器，不把测试内容发给外部服务。"""
    provider = obs._provider()
    memory = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    monkeypatch.setattr(obs, "provider", provider)
    yield memory
    provider.shutdown()


def ask(client, question="我能查看哪些年报"):
    """创建隔离会话，等到后台终态再取鉴权详情。"""
    key = client.post("/api/v1/conversations").json()["id"]
    response = client.post(BASE, json={"conversation_id": key, "question": question},
                           headers={"Idempotency-Key": uuid4().hex})
    assert response.status_code == 202, (response.status_code, response.text)
    url = BASE + "/" + response.json()["task_id"]
    assert "event: end" in client.get(url + "/events").text
    return client.get(url).json()


@pytest.mark.parametrize("reason,hint", [("judge_reject", "未通过核验"), ("judge_error", "核验服务"),
                                          ("persistence", "未能保存")])
def test_blocker(web, enterprise, access_db, traces, monkeypatch, reason, hint):
    """同为核验后失败，必须区分拒绝、异常与提交失败，并保护敏感内容。"""
    judge = Mock(return_value={"status": "pass"})
    web.invoke.return_value = submit_analysis("可从需求和成本变化两方面理解经营风险。")
    if reason == "judge_reject":
        judge.return_value = {"status": "reject", "issues": [{"code": "private-secret", "message": "敏感原文"}]}
    elif reason == "judge_error":
        judge.side_effect = RuntimeError("private-secret")
    else:
        monkeypatch.setattr(TurnRepository, "append", Mock(side_effect=RuntimeError("private-secret")))
    web.verifier = DefaultAnswerVerifier(ModelJudge(judge))
    with web.client(enterprise.token) as client:
        # 目录直答按 P1 设计不进评审。追踪评审失败时需要开放式输入。
        result = ask(client, "如何理解年报中的经营风险")
        assert result["status"] == "failed" and hint in result["failure_hint"], result
        with access_db.sessions() as session:
            row = session.scalar(select(JobRecord).filter_by(task_id=UUID(result["task_id"])))
            assert row.attempted_run_id and row.failure_code == reason and not row.run_id
            trace_id = row.trace_id
    spans = traces.get_finished_spans()
    root, = [s for s in spans if s.name == "chat.task"]
    assert root.attributes["rw.blocker"] == reason and format(root.context.trace_id, "032x") == trace_id
    for text in ("private-secret", "敏感原文", "如何理解年报中的经营风险", enterprise.token):
        assert text not in "".join(s.to_json() for s in spans)


def test_concurrent(web, enterprise, traces):
    """两次问答在同一应用并行，模型 Span 必须继承各自任务。"""
    with web.client(enterprise.token) as client, ThreadPoolExecutor(2) as pool:
        results = []
        for _ in range(4):  # 同一登录交错准入、外键检查、领取和回写
            results.extend(pool.map(ask, [client, client]))
    spans = traces.get_finished_spans()
    ids = {s.context.trace_id for s in spans if s.name == "agent.inference"}
    roots = {s.context.trace_id for s in spans if s.name == "chat.task"}
    assert len(ids) == 8 and ids == roots
    assert {s.attributes["rw.task_id"] for s in spans if s.name == "chat.task"} == {r["task_id"] for r in results}


def test_experiment(web, enterprise, traces):
    """使用两个隔离的新会话比较修复前后，禁止把结果正文存入实验文件。"""
    with web.client(enterprise.token) as client:
        case = export_case(client, dict(reviewed=True, question="我能查看哪些年报", expected=["五粮液"],
                                        forbidden=["list_reports"]), "a" * 32)
        web.invoke.return_value = AIMessage(content="list_reports")
        before = run_case(client, case, {"code": "before"})
        web.invoke.return_value = AIMessage(content="五粮液")
        after = run_case(client, case, {"code": "after"})
        assert compare(before, after)["pass_delta"] == 1
        assert before["task_id"] != after["task_id"] and "五粮液" not in str(after)
        case["metadata"][0]["scope"] = "changed"
        with pytest.raises(PermissionError):
            run_case(client, case, {})


@pytest.mark.skipif(os.getenv("RW_PHOENIX_TEST") != "1", reason="需本地 Phoenix")
def test_phoenix(web, enterprise, monkeypatch):
    """验证真实 OTLP 写入并读回完整后台执行树。"""
    import time
    from dotenv import dotenv_values
    import requests
    monkeypatch.setattr(obs, "provider", obs.provider)
    obs.configure()
    capture = []
    original = obs.finish_task

    def collect(state, status):
        """只匹配本次生成的追踪 ID。"""
        capture.append(state.trace_id)
        original(state, status)

    monkeypatch.setattr(obs, "finish_task", collect)
    try:
        web.verifier = DefaultAnswerVerifier(ModelJudge(lambda _: {"status": "pass"}))
        with web.client(enterprise.token) as client:
            result = ask(client, "如何理解年报中的经营风险")
            assert result["status"] == "completed"
        assert obs.provider.force_flush()
        headers = {"Authorization": "Bearer " + dotenv_values(".env.phoenix")["RW_PHOENIX_API_KEY"]}
        for _ in range(20):
            data = requests.get("http://127.0.0.1:6006/v1/projects/ReportWeave/traces",
                                params={"limit": 30, "include_spans": "true"}, headers=headers, timeout=5).json()
            for item in data["data"]:
                if item["trace_id"] != capture[0]:
                    continue
                names = {s["name"] for s in item["spans"]}
                if {"chat.task", "agent.run", "answer.verify", "verification.judge", "delivery.commit"} <= names:
                    from reportweave.observability.diagnosis import read_spans
                    summaries = read_spans(item["trace_id"])
                    assert any(row.get("verdict") == "pass" for row in summaries)
                    print("Phoenix", item["trace_id"], len(names))
                    return
            time.sleep(.25)
        pytest.fail("Phoenix 未收到本次完整任务")
    finally:
        obs.shutdown()


def test_repaired_answer(web, enterprise, traces):
    """拒绝一次后修复通过，根状态成功并保留首次分类。"""
    web.invoke.side_effect = [submit_analysis("关注需求变化。"), submit_analysis("关注需求和成本变化。")]
    judge = Mock(side_effect=[{"status": "repair", "issues": [{"code": "missing_evidence", "message": "补查"}]},
                              {"status": "pass"}])
    web.verifier = DefaultAnswerVerifier(ModelJudge(judge))
    with web.client(enterprise.token) as client:
        assert ask(client, "如何理解年报中的经营风险")["status"] == "completed"
    spans = traces.get_finished_spans()
    root, = [s for s in spans if s.name == "chat.task"]
    assert root.attributes["rw.first_issue"] == "judge_repair"
    assert "rw.blocker" not in root.attributes
    assert [s.attributes["rw.verdict"] for s in spans if s.name == "answer.verify"] == ["repair", "pass"]


def test_export_failure(web, enterprise, monkeypatch):
    """导出器持续连接失败也不能影响任务提交、幂等重放和用户交付。"""
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    exporter = Mock()
    exporter.export.side_effect = ConnectionError("offline")
    provider = obs._provider()
    provider.add_span_processor(BatchSpanProcessor(exporter))
    monkeypatch.setattr(obs, "provider", provider)
    try:
        with web.client(enterprise.token) as client:
            data = ask(client)
            assert data["status"] == "completed"
            assert client.get(BASE + "/" + data["task_id"]).json()["status"] == "completed"
        provider.force_flush()
        assert exporter.export.called and web.invoke.call_count == 1
    finally:
        provider.shutdown()
