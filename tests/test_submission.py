import json
import pytest
from langchain_core.messages import AIMessage
from reportweave.agent.runtime.guards import GuardPolicy
from reportweave.application.verification.verifier import DefaultAnswerVerifier
from reportweave.domain.requirements import FactRequirement, TaskRequirements
from test_turn_execution import app, ask, request
from test_fact_registry import row


def configure(app, mode):
    service, invoke, _ = app
    service.policy = GuardPolicy(delivery_mode=mode)
    service.verifier = DefaultAnswerVerifier()
    service.fast_path = False
    service.search_service.return_value = [row()]
    service.extractor = lambda q, history: TaskRequirements(original_question=q, answer_mode="open",
        facts=[FactRequirement(id=str(y), year=y, stock_code="000858", metric="研发费用", source=q)
               for y in (2024, 2023)], deliverables={"table"})
    return service, invoke


def submit(**data):
    return AIMessage(content="", tool_calls=[dict(name="submit_answer", id="s", args=data)])


@pytest.mark.parametrize("mode", ["incremental","render"])
def test_partial_patch_recovers_and_keeps_raw_evidence(app, mode):
    service, invoke = configure(app, mode)
    invoke.side_effect = [request(), submit(bindings=[dict(id="2024", ref="E1"),dict(id="2023",ref="E99")]),
                          submit(bindings=[dict(id="2023",ref="E1")])]
    result = ask(service, "列出两年研发费用")
    assert result.answer, result
    assert result.diagnostics["submissions"][-1]["reused"] == 1
    assert {f.year for f in result.delivery.facts} == {2024,2023}
    assert all(f.citation.chunk_id == "row" for f in result.delivery.facts)


def test_json_reference_without_tools(app):
    service, invoke = configure(app, "reference")
    invoke.side_effect = [request(), AIMessage(content=json.dumps({"bindings":[
        dict(id=str(y),ref="E1") for y in (2024,2023)]}))]
    assert ask(service, "列出两年研发费用").answer


def test_reference_only_cannot_authorize_fact(app):
    service, invoke = configure(app, "incremental")
    service.search_service.return_value = [row().model_copy(update={"usage":"reference_only"})]
    invoke.side_effect = [request(), submit(bindings=[dict(id="2024",ref="E1")]),
                          submit(bindings=[dict(id="2024",ref="E1")])]
    assert not ask(service, "列出两年研发费用").answer


def test_replacement_invalidates_previous_binding(app):
    service, invoke = configure(app, "incremental")
    invoke.side_effect = [
        request(), submit(bindings=[dict(id="2024", ref="E1")]),
        submit(bindings=[dict(id="2024", ref="E9"), dict(id="2023", ref="E1")]),
        submit(analysis="证据是否齐全？")]
    result = ask(service, "列出两年研发费用")
    assert not result.answer
    assert result.diagnostics["submissions"][-1]["bound"] == 1


def test_raw_numbers_cannot_override_authoritative_rows(app):
    service, invoke = configure(app, "render")
    invoke.side_effect = [request(), submit(bindings=[dict(id=str(y), ref="E1", value="9999")
                                                      for y in (2024,2023)])]
    result = ask(service, "列出两年研发费用")
    assert {f.value for f in result.delivery.facts} == {1000,1200}
    assert "9999" not in result.answer


def test_new_requirements_can_only_extend_original(app):
    service, invoke = configure(app, "incremental")
    change = dict(id="2024",year=2024,stock_code="000858",metric="支出",source="研发费用")
    invoke.side_effect = [request(), submit(additions=[change]),
                          submit(bindings=[dict(id=str(y),ref="E1") for y in (2024,2023)])]
    result = ask(service, "列出两年研发费用")
    assert result.state.repairs == 1
    assert all(f.metric == "研发费用" for f in result.delivery.facts)


@pytest.mark.parametrize("metric, value", [("注册地址","甲市东区"),("服务品牌","星云")])
def test_mixed_source_types(app, metric, value):
    from reportweave.domain.chunks import Chunk
    service, invoke = configure(app, "render")
    service.search_service.return_value = [row(),Chunk(document_version_id="a", chunk_id="other",
        kind="text", sources=[{"pdf_page":5}], text=metric+"："+value, usage="evidence")]
    service.extractor = lambda q, history: TaskRequirements(original_question=q,answer_mode="open",facts=[
        FactRequirement(id="entity", year=2024, stock_code="000858", metric=metric, kind="text", source=q),
        FactRequirement(id="cost", year=2024, stock_code="000858", metric="研发费用",source=q)],
        deliverables={"table"})
    invoke.side_effect = [request(), submit(bindings=[dict(id="entity",ref="E2",value=value),
                                                      dict(id="cost",ref="E1")])]
    result = ask(service, "研发费用和"+metric)
    assert result.answer and value in result.answer
    assert len(result.delivery.facts) == 1 and result.delivery.facts[0].id == "cost"


def test_reserved_output_tracks_load_not_specific_questions():
    from reportweave.application.verification.submission import EvidenceSession
    from types import SimpleNamespace as NS
    session = EvidenceSession("render", NS(reports=[]))
    task = NS(facts=[NS(id=i) for i in range(80)], answer_mode="open")
    budget = NS(context_window=32000, reserved_output=2048)
    assert session.output_limit(task,budget) == 2048
    session.hits = {"hit":object()}
    assert session.output_limit(task,budget) == 4096
    session.saved = {r.id:None for r in task.facts}
    assert session.output_limit(task,budget) == 2048


def test_extension_without_removing_original_evidence(app):
    service, invoke = configure(app, "incremental")
    service.extractor = lambda q, history: TaskRequirements(original_question=q, answer_mode="open",
        facts=[FactRequirement(id="a", year=2024, stock_code="000858", metric="研发费用",source=q)])
    more = dict(id="b",year=2023,stock_code="000858",metric="研发费用",source="两年研发费用")
    invoke.side_effect = [request(), submit(additions=[more],bindings=[
        dict(id="b",ref="E1"),dict(id="a",ref="E1")])]
    result = ask(service, "列出两年研发费用")
    assert {f.id for f in result.delivery.facts} == {"a","b"}


@pytest.mark.parametrize("source", [dict(ref="E1",page=8), dict(ref="E1",quote="另一个来源"),
                                    dict(ref="E404")])
def test_failed_supplementary_quote_preserves_verified_rows(app, source):
    service, invoke = configure(app, "incremental")
    invoke.side_effect = [request(), submit(bindings=[dict(id=str(y),ref="E1") for y in (2024,2023)],
                                            citations=[source],analysis="此结论应被替换"),
                          submit(analysis="按原文列报。")]
    result = ask(service, "列出两年研发费用")
    assert result.answer and "此结论" not in result.answer
    assert result.diagnostics["submissions"][-1]["reused"] == 2


def test_cross_tenant_or_stale_alias_cannot_be_replayed(app):
    service, invoke = configure(app, "incremental")
    bindings = [dict(id=str(y),ref="E1") for y in (2024,2023)]
    invoke.side_effect = [request(), submit(bindings=bindings)]
    assert ask(service, "列出两年研发费用").answer
    invoke.side_effect = [submit(bindings=bindings),submit(bindings=bindings)]
    result = ask(service, "列出两年研发费用",user="other",session="different")
    assert not result.answer and not result.diagnostics["submissions"][0]["bound"]


def test_other_company_evidence_cannot_fill_requested_slots(app):
    service, invoke = configure(app, "incremental")
    service.extractor = lambda q, history: TaskRequirements(original_question=q, answer_mode="open",
        facts=[FactRequirement(id="z", year=2024, stock_code="600519", metric="研发费用",source=q)])
    patch = submit(bindings=[dict(id="z",ref="E1")])
    invoke.side_effect = [request(),patch,patch]
    result = ask(service, "列出研发费用")
    assert not result.answer and result.diagnostics["submissions"][0]["invalid"] == 1



def test_server_delivery_override_and_reflection_compatibility(monkeypatch):
    from unittest.mock import Mock
    from reportweave.interfaces.runtime import build_chat
    def make():
        return build_chat(Mock(), Mock(), Mock(), Mock(), None, Mock(), names={})
    monkeypatch.delenv("RW_REFLECTION_MODE", raising=False)
    for mode in ("legacy", "reference"):
        monkeypatch.setenv("RW_DELIVERY_MODE", mode)
        policy = make().policy
        assert (policy.delivery_mode, policy.reflection) == (mode, "off")
    monkeypatch.setenv("RW_REFLECTION_MODE", "revise")
    with pytest.raises(ValueError, match="反思需要"):
        make()
    monkeypatch.setenv("RW_DELIVERY_MODE", "incremental")
    monkeypatch.setenv("RW_REFLECTION_MODE", "off")
    assert make().policy.reflection == "off"
    monkeypatch.setenv("RW_DELIVERY_MODE","unknown")
    with pytest.raises(ValueError):
        make()
