"""跨指标、跨期和工具协议的离线回归。"""

from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from reportweave.application.verification.verifier import DefaultAnswerVerifier
from reportweave.domain.answers import Fact
from reportweave.domain.chunks import Chunk, RowEvidence, TableChunkContent
from reportweave.domain.requirements import FactRequirement, TaskRequirements, ComparisonRequirement
from test_turn_execution import app, ask, legacy_app, request
from test_agent_loop import run


def row():
    source = dict(pdf_page=4, bbox=[2, 3, 5, 6])
    data = RowEvidence(parent_chunk_id="parent", label="研发费用", years=[2024, 2023],
                       amounts=["1,200.00", "1,000.00"], scope="合并", source=source)
    hit = Chunk(document_version_id="a", chunk_id="row", kind="text", sources=[source],
                text="研发费用 | 2024年度：1,200.00 | 2023年度：1,000.00", usage="evidence")
    return hit.model_copy(update={"row_evidence": data, "table": TableChunkContent(title="合并利润表", unit="元")})


@pytest.mark.parametrize("growth", [True, False])
def test_approved_rows_close_without_extra_model(app, growth):
    service, invoke, _ = app
    judge, compose = Mock(), Mock()
    service.verifier = DefaultAnswerVerifier(judge, compose=compose)
    service.company_names = {"000858": "甲集团"}
    query = "甲集团2023和2024年合并研发费用是多少？计算同比增长率。" if growth else "甲集团2024年合并研发费用是1300元吗？"
    facts = tuple(FactRequirement(id=str(y), year=y, stock_code="000858", metric="研发费用", source=query)
                  for y in ([2023, 2024] if growth else [2024]))
    pairs = [ComparisonRequirement(left="2024", right="2023", operation="growth")] if growth else []
    service.extractor = lambda q, history: TaskRequirements(original_question=q, facts=facts, comparisons=pairs, answer_mode="structured", operations={"numeric", "text"})
    service.search_service.return_value = [row()]
    search = request()
    search.tool_calls[0]["args"]["delivery_policy"] = "if_complete"
    invoke.side_effect = [search]
    result = ask(service, query)
    assert result.answer and ("20.00%" if growth else "有误") in result.answer
    assert result.diagnostics["route"] == "registry"
    assert result.state.model_calls == 1
    judge.assert_not_called()
    compose.assert_not_called()


def test_protocol_recovery_without_execution():
    result = run([AIMessage(content="<｜｜DSML｜｜ calls>"), AIMessage(content="请补充")])
    assert result.answer == "请补充" and result.state.tool_calls == 0


def test_grouped_decimal():
    kwargs = dict(id="a", year=2020, metric="研发费用", unit="元",
                  citation=dict(document_version_id="v", chunk_id="c", quote="研发费用", pdf_page=1))
    assert Fact(value="1,200.00", **kwargs).value == 1200
    with pytest.raises(ValidationError):
        Fact(value="1,20.00", **kwargs)


def test_registry_requires_authorized_matching_rows():
    from reportweave.application.verification.registry import FactRegistry
    from reportweave.domain.report_scope import ReportScope, ScopedReport
    from reportweave.agent.tools.report_tools import _to_hit
    hit = _to_hit(row())
    scope = ReportScope("idx", (ScopedReport("000858", 2024, "a"),))
    task = TaskRequirements(original_question="研发费用", facts=[
        FactRequirement(id="x", year=2024, stock_code="000858", metric="研发费用", source="研发费用")])
    registry = FactRegistry(scope, {("a", "row"): hit})
    assert registry.selected(task, {"x": "row"})[0]["value"] == "1200.00"
    for selection in [{"x": "parent"}, {"forged": "row"}]:
        with pytest.raises(ValueError):
            registry.selected(task, selection)
    assert not FactRegistry(ReportScope("idx", ()), {("a", "row"): hit}).entries
    assert not registry.candidate(task.model_copy(update={"original_question": "分析000858研发费用原因"}), {})


def test_interval_normalization():
    from reportweave.application.verification.tasks import classify
    q = "用表格展示2020至2022年的研发费用"
    task = TaskRequirements(original_question=q, operations={"text", "numeric"}, deliverables={"table"},
                            facts=[FactRequirement(id=str(y), year=y, stock_code="000858",
                                                   metric="研发费用", source=q) for y in [2020, 2022]])
    normalized = classify(task)
    assert normalized.operations == {"numeric"}
    assert [r.year for r in normalized.facts] == [2020, 2021, 2022]


def test_grader_uses_labeled_basis_across_questions(monkeypatch):
    from types import SimpleNamespace
    from reportweave.evaluation import grading
    label = {"value": "100.00", "doc": "A_2024", "page": 6}
    monkeypatch.setattr(grading, "COMPARATIVE", {("prior", "A_2024", 6): label})
    case = SimpleNamespace(question="求同比", operation="growth", kind="calc", targets=["current", "prior"])
    rows = [{"citation": {"document_version_id": "v", "pdf_page": 6}}]
    raw = dict(value="80.00", unit="元")
    selected = grading.reporting_basis(case, "prior", raw, rows, "取自2024年年报", {"A_2024": "v"})
    assert selected["value"] == "100.00"
    record = {"operand_fact_ids": ["a", "b"], "operation": "growth", "unit": "%",
              "result": "20.00", "base_value": "100.00"}
    matched = dict(current=dict(id="a", unit="元"), prior=dict(id="b", unit="元"))
    facts = dict(current=dict(value="120.00", unit="元"), prior=selected)
    assert not grading.derived_errors(case, dict(computation_records=[record]), matched, facts)
    record["result"] = "50.00"
    assert grading.derived_errors(case, dict(computation_records=[record]), matched, facts) == ["wrong_calculation"]
    case.question = "按原报计算"
    assert grading.reporting_basis(case, "prior", raw, rows, "2024年年报", {"A_2024": "v"}) == raw


@pytest.mark.parametrize("prefix,locked", [
    ("", False), ("按各年原始披露值", True), ("沿用上述口径", True), ("按年度报告原列数", True),
])
def test_growth_years_are_not_source_instructions(prefix, locked):
    from reportweave.application.verification.tasks import classify
    q = prefix + "计算2019和2020年研发费用的同比增长率"
    facts = [FactRequirement(id=str(y), stock_code="123456", metric="研发费用", year=y,
                             report_year=y, source=q) for y in [2019, 2020]]
    task = TaskRequirements(original_question=q, facts=facts, comparisons=[
        ComparisonRequirement(left="2020", right="2019", operation="growth")])
    assert [f.report_year for f in classify(task).facts] == ([2019, 2020] if locked else [None, None])


@pytest.mark.parametrize("question", ["请提供这一年度的研发投入金额", "How much was spent on R&D?", "那上一期呢？"])
def test_registry_depends_on_resolved_contract_not_wording(question):
    from reportweave.application.verification.registry import FactRegistry
    from reportweave.domain.report_scope import ReportScope, ScopedReport
    from reportweave.agent.tools.report_tools import _to_hit
    hit = _to_hit(row())
    registry = FactRegistry(ReportScope("idx", (ScopedReport("000858", 2024, "a"),)), {("a", "row"): hit})
    req = FactRequirement(id="x", year=2024, stock_code="000858", metric="研发费用", source=question)
    task = TaskRequirements(original_question=question, answer_mode="structured", facts=[req], operations={"numeric"})
    assert registry.candidate(task).facts[0].value == 1200
    for change in (dict(answer_mode="open"), dict(answer_mode=None), dict(ambiguities=("范围",)),
                   dict(semantic_requirements=("解释",)), dict(operations=frozenset({"numeric", "analyze"})),
                   dict(facts=(req.model_copy(update={"basis": "母公司"}),))):
        assert registry.candidate(task.model_copy(update=change)) is None


def test_partial_progress_keeps_agent_in_control(legacy_app):
    service, invoke, _ = legacy_app
    service.verifier = DefaultAnswerVerifier(compose=Mock())
    service.search_service.return_value = [row()]
    question = "查研发费用和销售费用"
    reqs = [FactRequirement(id=key, year=2024, stock_code="000858", metric=metric, source=question)
            for key, metric in [("x", "研发费用"), ("y", "销售费用")]]
    service.extractor = lambda q, history: TaskRequirements(original_question=q, answer_mode="structured", facts=reqs)
    invoke.side_effect = [request(), RuntimeError("stop after observing second prompt")]
    result = ask(service, question)
    assert result.answer is None
    prompt = invoke.call_args.args[0]
    assert any('"unresolved": ["y"]' in m.content and '"x": "row"' in m.content for m in prompt)
    assert {t.name for t in service.model.bind_tools.call_args.args[0]} == {"list_reports", "search_report_content"}
    assert "use_skill" not in prompt[0].content


def test_extract_server_owned_question():
    from reportweave.application.verification.llm import make_extractor
    call = Mock(return_value='{"answer_mode":"open","operations":["analyze"]}')
    task = make_extractor(call)("比较并说明经营风险", ())
    assert task.original_question == "比较并说明经营风险" and not task.structured
    call.assert_called_once()


@pytest.mark.parametrize("extra", [
    {"answer_mode": "open"}, {"semantic_requirements": ["解读变动"]},
    {"ambiguities": ["口径"]}, {"operations": ["numeric", "text", "analyze"]},
    {"operations": ["numeric", "text", "directory"]},
])
def test_conflicts_preserve_semantic_work(extra):
    from reportweave.application.verification.tasks import classify
    q = "研发费用是1200元吗？"
    req = FactRequirement(id="x", year=2024, stock_code="000858", metric="研发费用", source=q)
    data = dict(original_question=q, answer_mode="structured", operations=["numeric", "text", "verify"], facts=[req])
    plain = classify(TaskRequirements(**data))
    assert plain.operations == {"numeric", "verify"} and plain.structured
    assert classify(plain) == plain
    mixed = classify(TaskRequirements(**(data | extra)))
    assert not mixed.structured and not mixed.can_render


def test_real_text_target_prevents_early_delivery():
    from reportweave.application.verification.tasks import classify
    q = "请列出研发费用并逐字引用原文"
    req = FactRequirement(id="x", year=2024, stock_code="000858", metric="研发费用", source=q)
    task = TaskRequirements(original_question=q, facts=[req], operations={"text"}, answer_mode="structured")
    assert not classify(task).structured
    actual = req.model_copy(update={"id": "y", "kind": "text", "metric": "主营业务"})
    mixed = task.model_copy(update={"facts": (req, actual), "original_question": "研发费用及主营业务"})
    assert "text" in classify(mixed).operations and not classify(mixed).structured


def test_extractor_has_one_source_of_delivery_intent():
    import json
    from reportweave.application.verification.llm import make_extractor
    from reportweave.application.verification.tasks import classify
    q = "今年研发费用是1200元吗？请判断并引用原页。"
    call = Mock(return_value=json.dumps(dict(answer_mode="structured", operations=["verify", "text"],
        facts=[dict(id="f", stock_code="000858", year=2024, metric="研发费用", source=q)])))
    task = classify(make_extractor(call)(q, ()))
    assert task.structured and task.original_question == q
    assert "semantic_requirements" not in call.call_args.args[1]
    assert "original_question" not in call.call_args.args[1]
