from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage

from reportweave.agent.context.budget import ContextBudget, TiktokenCounter
from reportweave.agent.memory.session import InMemorySessionStore
from reportweave.agent.runtime.events import InMemoryEventSink
from reportweave.agent.runtime.guards import CancellationToken, GuardPolicy
from reportweave.agent.runtime.state import RunContext
from reportweave.application.conversation.turn_execution import TurnExecutor
from reportweave.domain.chunks import Chunk
from reportweave.domain.documents import ReportType
from reportweave.domain.indexes import IndexManifest


@pytest.fixture
def app():
    access = SimpleNamespace(index="idx", allowed={"a", "b"})
    artifact = dict(strategy={"key": "s"}, backend={"key": "b"}, location="test", record_count=2)

    def resolve(user):
        ctx = RunContext(caller_id=user, index_version_id=access.index, allowed_document_version_ids=access.allowed,
                         max_model_calls=4, max_tool_calls=3, timeout_seconds=10)
        manifest = IndexManifest(index_version_id=access.index, built_at="2026-01-01T00:00:00Z",
                                 inputs=[dict(document_version_id=d, chunk_artifact_path="c", chunk_count=1,
                                              chunk_artifact_sha256="a" * 64) for d in ("a", "b")],
                                 lexical=artifact, vector=artifact)
        return ctx, manifest

    docs = Mock()
    docs.get_version.side_effect = lambda key: SimpleNamespace(version_id=key, identity=SimpleNamespace(
        report_type=ReportType.ANNUAL_REPORT_FULL, stock_code="000858" if key == "a" else "600519", report_year=2024))
    model = Mock()
    invoke = model.bind_tools.return_value.invoke
    invoke.return_value = AIMessage(content="回答")
    hit = Chunk(document_version_id="a", chunk_id="c", kind="text", text="原始证据",
                sources=[{"pdf_page": 1}], usage="evidence")
    service = TurnExecutor(store=InMemorySessionStore(), documents=docs, resolve_access=resolve, model=model,
                          search_service=Mock(return_value=[hit]), is_deliverable=Mock(return_value=True),
                          budget=ContextBudget(context_window=8000, reserved_output=500, safety_margin=100),
                          counter=Mock(is_estimated=True, count_request=Mock(return_value=50)))
    return service, invoke, access


@pytest.fixture
def legacy_app(app):
    """旧版直接返回答案的回放仍须覆盖回退协议。"""
    app[0].policy = GuardPolicy(delivery_mode="legacy", row_delivery="auto")
    return app


def ask(service, question="五粮液2024年营收？", user="u", session="s", **kwargs):
    return service.execute_turn(question, caller_id=user, session_id=session, **kwargs)


def request(directory=False, code="000858"):
    args = {} if directory else dict(stock_code=code, report_year=2024, query="营收")
    name = "list_reports" if directory else "search_report_content"
    return AIMessage(content="", tool_calls=[dict(id="tc", name=name, args=args)])


def test_manual_review_delivery_and_history(legacy_app):
    from reportweave.application.verification.verifier import DefaultAnswerVerifier
    from reportweave.domain.answers import Answer

    service, invoke, access = legacy_app
    service.company_names = {"000858": "五粮液"}
    service.verifier = DefaultAnswerVerifier()
    service.event_sink = InMemoryEventSink()
    source = Chunk(document_version_id="a", chunk_id="hint", kind="text", text="营业收入 999元",
                   sources=[{"pdf_page": 12}], usage="reference_only")
    service.search_service.return_value = [source]
    answer = Answer(text="模型自拟结论", pending_review=[
        dict(fact_id="f1", document_version_id="a", chunk_id="hint")])
    invoke.side_effect = [request(), AIMessage(content=answer.model_dump_json())]
    result = ask(service)
    assert result.state.status == "completed"
    assert "待人工核验" in result.answer and "12页" in result.answer
    material, = result.delivery.pending_review
    assert material.source.text == source.text and material.status == "pending_review"
    assert not result.delivery.citations and not result.delivery.calculations
    turn, = service.store.load("u", "s")
    assert turn.document_version_ids == {"a"} and not turn.evidence_refs
    assert "999" not in turn.answer and "自拟" not in turn.answer
    assert service.event_sink.events[-1].status == "pending_review"
    from reportweave.domain.report_scope import ReportScope
    assert not service._load_history("u", "s", ReportScope("idx", ()))


def test_followup_uses_only_approved_pair_and_inherits_sources(app):
    service, invoke, access = app
    invoke.side_effect = [request(), AIMessage(content="100元"), AIMessage(content="0.01万元"),
                          AIMessage(content="已切换公司")]
    first = ask(service)
    ask(service, "换成万元")
    assert [m.content for m in invoke.call_args.args[0][1:]] == ["五粮液2024年营收？", "100元", "换成万元"]
    a, b = service.store.load("u", "s")
    assert a.run_id == first.state.run_id != b.run_id
    assert a.evidence_refs[0].chunk_id == "c"
    assert a.document_version_ids == b.document_version_ids == {"a"}
    access.allowed = {"b"}
    ask(service, "贵州茅台呢？")
    assert len(invoke.call_args.args[0]) == 2


@pytest.mark.parametrize("change", ["index", "user", "session", "revoke"])
def test_directory_history_isolation(app, change):
    service, invoke, access = app
    invoke.side_effect = [request(True), AIMessage(content="敏感目录"), AIMessage(content="回答")]
    ask(service)
    assert service.store.load("u", "s")[0].document_version_ids == {"a", "b"}
    if change == "index":
        access.index = "new"
    if change == "revoke":
        access.allowed = {"a"}
    ask(service, user="other" if change == "user" else "u", session="other" if change == "session" else "s")
    assert len(invoke.call_args.args[0]) == 2


@pytest.mark.parametrize("case", ["failure", "cancel", "reject"])
def test_no_commit(app, case):
    service, invoke, _ = app
    token = CancellationToken()
    if case == "failure":
        invoke.side_effect = RuntimeError()
    elif case == "cancel":
        token.cancel()
    else:
        service.is_deliverable.return_value = False
    result = ask(service, cancellation=token)
    assert result.answer is None and not service.store.load("u", "s")
    assert service.is_deliverable.call_count == int(case == "reject")


def test_validation_and_cleanup(app):
    service, invoke, _ = app
    for invalid in (dict(user=""), dict(session=" "), dict(question=" ")):
        with pytest.raises(ValueError):
            ask(service, **invalid)
    resolve = service.resolve_access
    service.resolve_access = lambda user: resolve("other")
    with pytest.raises(ValueError, match="身份"):
        ask(service)
    invoke.assert_not_called()
    assert not service.coordinator._queues


def test_followup_waits_for_commit_but_other_session_progresses(app):
    service, invoke, _ = app
    started, release, submitted = Event(), Event(), Event()
    seen = {}

    def respond(messages):
        question = messages[-1].content
        seen[question] = [m.content for m in messages[1:]]
        if question == "第一问":
            started.set()
            assert release.wait(5)
        return AIMessage(content=question + "回答")

    def followup():
        submitted.set()
        return ask(service, "那上一年呢？")

    invoke.side_effect = respond
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(ask, service, "第一问")
        try:
            assert started.wait(2)
            second = pool.submit(followup)
            assert submitted.wait(2)
            other = pool.submit(ask, service, "独立", session="other")
            assert other.result(timeout=2).answer == "独立回答"
            assert not second.done()
        finally:
            release.set()
        assert first.result().answer and second.result().answer
    assert seen["那上一年呢？"] == ["第一问", "第一问回答", "那上一年呢？"]
    assert not service.coordinator._queues


def test_switch_company_and_empty_search_still_tracks_source(app):
    service, invoke, access = app
    invoke.side_effect = [request(), AIMessage(content="第一家公司"), request(code="600519"),
                          AIMessage(content="未找到数据"), AIMessage(content="新回答")]
    ask(service)
    service.search_service.return_value = []
    ask(service, "改查贵州茅台")
    assert [c.kwargs["document_version_id"] for c in service.search_service.call_args_list] == ["a", "b"]
    latest = service.store.load("u", "s")[-1]
    assert latest.document_version_ids == {"a", "b"} and not latest.evidence_refs
    access.allowed = {"a"}
    ask(service, "继续")
    assert [m.content for m in invoke.call_args.args[0][1:]] == ["五粮液2024年营收？", "第一家公司", "继续"]


def test_reference_only_is_not_recorded_as_evidence(app):
    service, invoke, _ = app
    hit = service.search_service.return_value[0]
    service.search_service.return_value = [hit.model_copy(update={"usage": "reference_only"})]
    invoke.side_effect = [request(), AIMessage(content="只有定位信息")]
    ask(service)
    saved = service.store.load("u", "s")[0]
    assert saved.document_version_ids == {"a"} and not saved.evidence_refs


def test_chat_pipeline_with_real_counter_middleware_events_and_memory(app):
    service, invoke, _ = app
    observed = []

    @contextmanager
    def observe(call):
        observed.append((call.run_id, call.kind))
        yield

    service.middleware = (observe,)
    service.event_sink = InMemoryEventSink()
    service.counter = TiktokenCounter()
    invoke.side_effect = [request(True), request(), AIMessage(content="年报回答"), AIMessage(content="追问回答")]
    first = ask(service)
    second = ask(service, "那上一年呢？")
    assert [first.answer, second.answer] == ["年报回答", "追问回答"]
    assert [m.content for m in invoke.call_args.args[0][1:]] == ["五粮液2024年营收？", "年报回答", "那上一年呢？"]
    assert observed == [(first.state.run_id, k) for k in ("run", "model", "tool", "model", "tool", "model")] + [
        (second.state.run_id, "run"), (second.state.run_id, "model")
    ]
    saved = service.store.load("u", "s")
    assert [t.run_id for t in saved] == [first.state.run_id, second.state.run_id]
    assert saved[0].evidence_refs[0].chunk_id == "c"
    assert saved[1].document_version_ids == {"a", "b"}
    events = service.event_sink.events
    assert [e.run_id for e in events if e.event_type == "run_finished"] == [t.run_id for t in saved]
    assert [e.evidence for e in events if e.event_type == "tool_finished"] == [(), (("a", "c"),)]
    assert all(e.context_stats.used_tokens > 0 for e in events if e.event_type == "model_started")
    assert "原始证据" not in repr(events)


def test_chat_budget_failure_skips_model_validation_and_commit(app):
    service, invoke, _ = app
    service.budget = ContextBudget(context_window=50, reserved_output=1, safety_margin=0)
    result = ask(service)
    assert result.state.status == "budget_exhausted" and result.answer is None
    invoke.assert_not_called()
    service.is_deliverable.assert_not_called()
    assert not service.store.load("u", "s")


@pytest.mark.parametrize("case", ["repeat", "reject", "cancel"])
def test_structured_review_failures_do_not_commit(legacy_app, case):
    from reportweave.application.verification.contracts import VerificationResult

    service, invoke, _ = legacy_app
    service.verifier = Mock()
    token = CancellationToken()

    def review(*args):
        if case == "cancel":
            token.cancel()
        return VerificationResult.problem("missing", "缺少数据", reject=case == "reject")

    service.verifier.verify.side_effect = review
    result = ask(service, cancellation=token)
    assert invoke.call_count == (2 if case == "repeat" else 1)
    assert result.state.status == ("cancelled" if case == "cancel" else "failed")
    assert not service.store.load("u", "s") and result.answer is None
    if case == "repeat":
        assert "未取得" in result.state.stop_reason
        assert invoke.call_args.args[0][-1].name == "verification_feedback"


def test_verified_delivery_chart_and_audit_from_tool_batch(legacy_app):
    import json
    from reportweave.application.verification.verifier import DefaultAnswerVerifier

    service, invoke, _ = legacy_app
    service.verifier = DefaultAnswerVerifier()
    service.company_names = {"000858": "五粮液", "600519": "贵州茅台"}
    service.event_sink = InMemoryEventSink()

    def search(document_version_id, **kwargs):
        value = 120 if document_version_id == "a" else 100
        return [Chunk(document_version_id=document_version_id, chunk_id="c", kind="text", usage="evidence",
                      text=f"营业收入为{value}万元", sources=[{"pdf_page": 1}])]

    service.search_service.side_effect = search
    calls = [{**request(code=code).tool_calls[0], "id": code} for code in service.company_names]
    facts = [dict(id=f"f{i}", metric="营业收入", year=2024, value=v, unit="万元",
                  citation=dict(document_version_id=d, chunk_id="c", pdf_page=1, quote=f"营业收入为{v}万元"))
             for i, (d, v) in enumerate([("a", 120), ("b", 100)], 1)]
    payload = dict(text="五粮液营收较高", facts=facts, table=["f1", "f2"],
                   chart=dict(kind="bar", fact_ids=["f1", "f2"]))
    invoke.side_effect = [AIMessage(content="", tool_calls=calls),
                          AIMessage(content=json.dumps(payload, ensure_ascii=False))]
    question = "比较五粮液和贵州茅台2024年营收差额，生成表格和柱状图"
    result = ask(service, question)
    assert "20万元" in result.answer and len(result.delivery.citations) == 2
    assert result.delivery.chart["series"][0]["data"] == ["120", "100"]
    assert question not in invoke.call_args.args[0][0].text
    assert service.store.load("u", "s")[0].answer == result.answer
    assert service.event_sink.events[-1].status == "committed"


def test_unavailable_without_search_needs_scope_proof(app):
    import json
    from reportweave.application.verification.verifier import DefaultAnswerVerifier

    service, invoke, access = app
    service.verifier = DefaultAnswerVerifier()
    service.company_names = {"000858": "五粮液"}
    invoke.return_value = AIMessage(content=json.dumps(dict(text="无法核实", unavailable=["f1"],
                                                            limitations=["当前可用资料不足"])))
    assert ask(service).answer is None
    access.allowed = set()
    result = ask(service)
    assert "资料不足" in result.answer and not result.delivery.chart


def test_request_identity_mismatch(app):
    """拒绝请求级解析器返回的其他身份，不能回退到演示入口。"""
    service, invoke, _ = app
    with pytest.raises(ValueError, match="身份"):
        ask(service, request_access=lambda _: service.resolve_access("other"))
    invoke.assert_not_called()



def test_extraction_budget_stop_is_a_turn_result(app):
    from reportweave.agent.runtime.guards import GuardPolicy, RunStopped
    from reportweave.agent.runtime.spend import current
    service, invoke, _ = app
    service.policy = GuardPolicy(mode="adaptive")
    service.verifier = Mock()
    service.extractor = Mock(side_effect=RunStopped("budget_exhausted", "费用额度耗尽"))
    result = ask(service)
    assert result.state.status == "budget_exhausted" and not result.answer
    assert current.get() is None
    invoke.assert_not_called()
