"""Offline tests for batch-scoped, optional row delivery."""
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from reportweave.agent.runtime.guards import GuardPolicy, RunGuards, CancellationToken
from reportweave.agent.runtime.loop import row_permission
from reportweave.agent.tools.contracts import SearchReportResult
from reportweave.agent.tools.report_tools import _to_hit
from reportweave.application.verification.verifier import DefaultAnswerVerifier
from reportweave.domain.requirements import FactRequirement, TaskRequirements

from test_turn_execution import app, ask, request
from test_fact_registry import row
from test_submission import submit


def search(vote=None, key="tc"):
    msg = request()
    msg.tool_calls[0]["id"] = key
    if vote is not None:
        msg.tool_calls[0]["args"]["delivery_policy"] = vote
    return msg


def setup(service, mode=None):
    if mode is not None:
        service.policy = GuardPolicy(row_delivery=mode)
    service.verifier = DefaultAnswerVerifier(compose=Mock(side_effect=AssertionError("unexpected prose")))
    service.search_service.return_value = [row()]
    service.extractor = lambda q, h: TaskRequirements(
        original_question=q, answer_mode="structured",
        facts=[FactRequirement(id="f", year=2024, metric="研发费用", stock_code="000858", source=q)])


@pytest.mark.parametrize("mode,vote,quick", [
    ("auto", None, True), ("off", None, False), ("agent", None, False),
    ("agent", "explore", False), ("agent", "if_complete", True),
])
def test_delivery_only_on_opt_in(app, mode, vote, quick):
    service, invoke, _ = app
    setup(service, mode)
    invoke.side_effect = [search(vote), submit(bindings=[dict(id="f", ref="E1")])]
    result = ask(service, "2024年合并研发费用是多少？")
    assert result.answer and result.delivery.facts[0].value == 1200
    assert result.diagnostics["row_decisions"][0]["candidate"] is quick
    assert result.state.model_calls == (1 if quick else 2)
    assert result.state.tool_calls == 1
    assert service.store.load("u", "s")[0].evidence_refs
    assert "delivery_policy" not in service.search_service.call_args.kwargs
    tools = service.model.bind_tools.call_args_list[0].args[0]
    spec = convert_to_openai_tool(next(x for x in tools if x.name == "search_report_content"))
    assert ("delivery_policy" in spec["function"]["parameters"]["properties"]) == (mode == "agent")


def test_batch_requires_unanimous_explicit_consent_and_success():
    a = search("if_complete", "a").tool_calls[0]
    b = search("if_complete", "b").tool_calls[0]
    body = SearchReportResult(hits=[_to_hit(row())]).model_dump_json()
    replies = [ToolMessage(content=body, tool_call_id=k) for k in "ab"]
    assert row_permission("agent", [a,b], replies) == "authorized"
    assert row_permission("agent", [a,b], replies[:1]) == "incomplete"
    assert row_permission("agent", [a,b], replies[::-1]) == "error"
    assert row_permission("agent", [a,request(True).tool_calls[0]], replies) == "mixed"
    assert row_permission("agent", [a,search("explore").tool_calls[0]], replies) == "explore"
    for data in ('{"hits":[]}', '{"code":"forbidden","message":"forbidden"}',
                 SearchReportResult(hits=[_to_hit(row().model_copy(update={"usage":"reference_only"}))]).model_dump_json()):
        assert row_permission("agent", [a], [ToolMessage(content=data, tool_call_id="a")]) != "authorized"


def test_mixed_batch_returns_control(app):
    service, invoke, _ = app
    setup(service,"agent")
    calls = search("if_complete").tool_calls + request(True).tool_calls
    calls[-1]["id"] = "directory"
    invoke.side_effect = [AIMessage(content="",tool_calls=calls), submit(bindings=[dict(id="f",ref="E1")])]
    result = ask(service, "2024年研发费用？")
    assert result.answer and result.state.model_calls == 2
    assert result.diagnostics["row_decisions"][0]["permission"] == "mixed"


def test_vote_cannot_bypass_repeat_guard(app):
    service, _, _ = app
    context, _ = service.resolve_access("u")
    guards = RunGuards(context, GuardPolicy(row_delivery="agent"), CancellationToken())
    assert guards.before_tool(search("explore").tool_calls[0]) == guards.before_tool(
        search("if_complete").tool_calls[0])


def test_authorization_does_not_survive_next_search(app):
    service, invoke, _ = app
    setup(service,"agent")
    service.search_service.side_effect = [[], [row()]]
    second = search(None, "next")
    second.tool_calls[0]["args"]["query"] = "研发费用"
    invoke.side_effect = [search("if_complete"), second, submit(bindings=[dict(id="f",ref="E1")])]
    result = ask(service, "2024年研发费用？")
    assert result.answer and result.state.model_calls == 3
    assert [s["permission"] for s in result.diagnostics["row_decisions"]] == ["no_evidence","explore"]


@pytest.mark.parametrize("mode", ["auto", "off", "agent"])
def test_workflow_unchanged(app, mode):
    service, invoke, _ = app
    setup(service, mode)
    service.extractor = lambda q, h: TaskRequirements(original_question=q, operations={"directory"})
    result = ask(service, "有哪些年报？")
    assert result.answer and result.diagnostics["route"] == "workflow"
    invoke.assert_not_called()


def test_ineligible_task_and_authorized_retry(app):
    service, invoke, _ = app
    setup(service,"agent")
    service.verifier = DefaultAnswerVerifier(compose=lambda *args: {"text":"核对原始数据。"})
    original = service.extractor
    service.extractor = lambda q,h: original(q,h).model_copy(update={"answer_mode":"open"})
    invoke.side_effect = [search("if_complete"),submit(bindings=[dict(id="f",ref="E1")])]
    result = ask(service,"说明2024年研发费用")
    assert result.answer and result.state.model_calls == 2
    assert not result.diagnostics["row_decisions"][0]["candidate"]


def test_revised_target_stays_on_full_path(app):
    service, invoke, _ = app
    setup(service)
    service.verifier = DefaultAnswerVerifier(compose=lambda *args: {"text":"核实过的材料。"})
    service.extractor = lambda q,h: TaskRequirements(original_question=q,answer_mode="structured",facts=[
        FactRequirement(id="f",metric="财务费用",year=2024,stock_code="000858",source=q)])
    edit = dict(reason="更正指标",replacements=[dict(id="f",metric="研发费用",year=2024,
                stock_code="000858",source="研发费用")])
    invoke.side_effect = [AIMessage(content="",tool_calls=[dict(id="fix",name="revise_task",args=edit)]),
                          search("if_complete"),submit(bindings=[dict(id="f",ref="E1")])]
    result = ask(service, "2024年研发费用是多少？")
    assert result.answer and result.state.model_calls == 3
    assert result.diagnostics["row_decisions"][0]["permission"] == "authorized"
    assert not result.diagnostics["row_decisions"][0]["candidate"]


def test_server_modes(monkeypatch):
    from reportweave.interfaces.runtime import build_chat
    def policy():
        return build_chat(Mock(), Mock(), Mock(), Mock(), None, Mock(), names={}).policy
    for key in ("RW_ROW_DELIVERY", "RW_DELIVERY_MODE", "RW_REFLECTION_MODE"):
        monkeypatch.delenv(key, raising=False)
    default = policy()
    assert default == GuardPolicy(attempt_timeout=50)
    assert (default.delivery_mode, default.reflection, default.row_delivery) == ("incremental", "revise", "agent")
    monkeypatch.setenv("RW_ROW_DELIVERY","auto")
    assert policy().row_delivery == "auto"
    monkeypatch.setenv("RW_ROW_DELIVERY","unknown")
    with pytest.raises(ValueError):
        policy()


def test_invalid_policy_cannot_trigger_search_or_delivery(app):
    service, invoke, _ = app
    setup(service, "agent")
    invoke.side_effect = [search("unknown"), search("if_complete", "second")]
    result = ask(service, "2024年研发费用？")
    assert result.answer and result.state.model_calls == 2
    service.search_service.assert_called_once()
    assert [e["candidate"] for e in result.diagnostics["row_decisions"]] == [False, True]
