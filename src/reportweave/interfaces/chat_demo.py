"""离线验收专用脚本。模拟两期披露和模型决策，运行真实的服务、工具与核验链路。"""

import json
from typing import Any

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda

from reportweave.agent.context.budget import ContextBudget, TiktokenCounter
from reportweave.agent.memory.session import InMemorySessionStore, SessionTurn
from reportweave.agent.runtime.guards import CancellationToken, GuardPolicy
from reportweave.agent.runtime.state import RunContext
from reportweave.application.conversation.turn_execution import TurnExecutor
from reportweave.domain.chunks import Chunk
from reportweave.domain.documents import DocumentVersion, ReportType
from reportweave.domain.indexes import IndexManifest
from reportweave.observability.run_store import RunStore

DEMO_USER = "local-demo"
VALUES = {2024: 120, 2023: 100}


class DemoDocuments:
    def get_version(self, key: str) -> DocumentVersion:
        return DocumentVersion(version_id=key, identity=dict(stock_code="000858", report_year=int(key),
                               report_type=ReportType.ANNUAL_REPORT_FULL), sha256="a" * 64,
                               source_path="demo", archive_path="demo",
                               identification_evidence=[dict(pdf_page=1, excerpt="模拟数据")])


def _access(user: str):
    artifact = dict(strategy={"key": "demo"}, backend={"key": "demo"}, location="demo", record_count=2)
    manifest = IndexManifest(index_version_id="demo", built_at="2026-01-01T00:00:00Z",
                             inputs=[dict(document_version_id=str(y), chunk_artifact_path="demo",
                                          chunk_artifact_sha256="a" * 64, chunk_count=1) for y in VALUES],
                             lexical=artifact, vector=artifact)
    return RunContext(caller_id=user, index_version_id="demo", allowed_document_version_ids=set(map(str, VALUES)),
                      max_model_calls=6, max_tool_calls=3, timeout_seconds=30), manifest


def _search(*, document_version_id: str, **kwargs: Any):
    year = int(document_version_id)
    return [Chunk(document_version_id=document_version_id, chunk_id="revenue", kind="text", usage="evidence",
                  text=f"五粮液（000858）{year}年年报，PDF 第3页。{year}年营业收入为{VALUES[year]}万元", sources=[{"pdf_page": 3}])]


class DemoModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return RunnableLambda(self.respond)

    @staticmethod
    def respond(messages):
        last = messages[-1]
        if isinstance(last, HumanMessage):
            if last.name != "verification_feedback":
                if "上一年" in last.text and "f1" not in last.text:
                    return AIMessage(content="请指定公司与年份")
                return AIMessage(content="待核实")  # 故意漏证以验证补查
            # 使用本轮任务中已解析的年份，避免从历史问句猜测。
            current = next(m for m in reversed(messages) if m.type == "human" and m.name != "verification_feedback")
            requirements = json.loads(current.text.rsplit("任务要求（以原问为准）：", 1)[1])
            year = requirements["facts"][0]["year"]
            return AIMessage(content="", tool_calls=[dict(id="demo", name="search_report_content",
                             args=dict(stock_code="000858", report_year=year, query="营业收入"))])
        if not isinstance(last, ToolMessage):
            raise ValueError("模拟模型缺少工具回执")
        hit = json.loads(last.text)["hits"][0]
        year = int(hit["document_version_id"])
        citation = dict(document_version_id=str(year), chunk_id=hit["chunk_id"], pdf_page=3, quote=hit["text"])
        answer = dict(text="模拟数据：" + hit["text"], facts=[dict(id="f1", metric="营业收入", year=year,
                      value=VALUES[year], unit="万元", citation=citation)])
        return AIMessage(content=json.dumps(answer, ensure_ascii=False))


def run_demo(store: RunStore, scenario: str = "normal", *, live_model=None,
             extract: bool = True, judge: bool = True):
    """可重复的故障注入只存在于演示入口。"""
    if scenario not in {"normal", "trim", "revoke", "timeout", "cancel"}:
        raise ValueError("未知演示场景")
    revoked = False

    def access(user):
        context, manifest = _access(user)
        if revoked:
            context = context.model_copy(update={"allowed_document_version_ids": frozenset()})
        if scenario == "timeout":
            context = context.model_copy(update={"timeout_seconds": 1e-12})
        if live_model is not None:
            context = context.model_copy(update={"timeout_seconds": 120})
        return context, manifest

    token = CancellationToken()
    if scenario == "cancel":
        token.cancel()

    # 两期演示和离线回放使用旧版 JSON 答案协议，独立于正式问答配置。
    options = {"policy": GuardPolicy(mode="fixed", delivery_mode="legacy", row_delivery="auto",
                                     attempt_timeout=45 if live_model is not None else 30)}
    diagnostics = []
    if live_model is not None:
        from reportweave.application.verification.llm import make_extractor, make_judge
        from reportweave.application.verification.verifier import DefaultAnswerVerifier

        options["extractor"] = make_extractor(live_model.json_call, {"000858": "五粮液"}) if extract else None
        class DemoVerifier(DefaultAnswerVerifier):
            def verify(self, task, answer, run, scope):
                decision = super().verify(task, answer, run, scope)
                diagnostics.append({"required": [(f.id, f.year, f.metric, f.unit, f.report_year) for f in task.facts],
                                    "provided": [(f.id, f.year, f.metric, f.unit) for f in answer.facts],
                                    "issues": [issue.code for issue in decision.issues]})
                return decision

        options["verifier"] = DemoVerifier(make_judge(live_model.json_call) if judge else None)
    service = TurnExecutor(store=InMemorySessionStore(), documents=DemoDocuments(), resolve_access=access,
                          model=live_model or DemoModel(responses=[]), **options, search_service=_search, event_sink=store,
                          company_names={"000858": "五粮液"}, counter=TiktokenCounter(),
                          budget=ContextBudget(context_window=16000, reserved_output=2048, safety_margin=512))
    for question in ("五粮液2024年营收？", "那上一年呢？"):
        if scenario == "trim" and "上一年" in question:
            # 让一条完整历史超过窗口，当前问题仍可独立组装。
            service.store.append(DEMO_USER, "demo", SessionTurn(
                run_id="demo-long", index_version_id="demo", document_version_ids=frozenset({"2024"}),
                question="五粮液2024年营收？", answer="长历史" * 10000,
            ))
        diagnostics.clear()
        start = len(live_model.calls) if live_model else 0
        result = service.execute_turn(question, caller_id=DEMO_USER, session_id="demo", cancellation=token)
        if scenario == "revoke":
            revoked = True
        yield {"checks": list(diagnostics), "question": question, "run_id": result.state.run_id, "status": result.state.status,
               "answer": result.answer, "repairs": result.state.repairs, "tools": result.state.tool_calls,
               "reason": result.state.stop_reason, "api_calls": live_model.calls[start:] if live_model else []}
