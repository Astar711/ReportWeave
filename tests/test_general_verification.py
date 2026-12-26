"""跨实体、财年和指标的回归，使用合成证据。"""

import pytest

from reportweave.application.verification.tasks import check_text, classify, resolve_claims
from reportweave.application.verification.verifier import _prepare_delivery
from reportweave.application.verification.evidence import check_amounts
from reportweave.agent.workflows.quick import request
from reportweave.domain.answers import Answer, Citation, Fact, TextFact
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.requirements import TaskRequirements, FactRequirement


def requirement(metric, **kw):
    return FactRequirement(id="r", stock_code="123456", year=2021, metric=metric, source=metric, **kw)


def cite(quote):
    return Citation(document_version_id="v", chunk_id="row", pdf_page=9, quote=quote)


@pytest.mark.parametrize("label", ["董事会秘书", "审计负责人", "办公城市"])
def test_entity_binding(label):
    req = requirement(label, kind="text")
    task = classify(TaskRequirements(original_question=label, facts=(req,)))
    scope = ReportScope("x", (ScopedReport("123456", 2021, "v"),))
    ref = cite(label + "：甲乙、其他字段：乙丙")
    for value in ("甲乙", label + "甲乙", label + "为甲乙", "乙丙", "甲", "其他字段乙丙"):
        item = TextFact(id="r", value=value, citation=ref)
        errors = check_text(task, Answer(text="甲乙和乙丙", text_facts=(item,)), scope)
        assert bool(errors) == (value in ("乙丙", "甲", "其他字段乙丙"))


@pytest.mark.parametrize("unit,canonical", [
    ("人民币千元", "千元"), ("CNY 万元", "万元"), ("人民币元", "元"), ("美元", "美元"),
    ("港元", "港元"), ("人民币亿元", "亿元"),
])
def test_currency_alias(unit, canonical):
    req = requirement("研发费用", unit=unit)
    fact = Fact(id="r", year=2021, metric=req.metric, unit=unit, value=20, citation=cite("研发费用"))
    assert req.unit == fact.unit == canonical and fact.value == 20


def test_directory_does_not_need_numeric_ids():
    task = classify(TaskRequirements(original_question="按公司列出所有年报及年度", deliverables={"table"}))
    assert request(task, {}) == ("list_reports", {})
    explicit = classify(TaskRequirements(original_question="用表格列出年报", operations={"directory"},
                                         deliverables={"table"}))
    assert explicit.deliverables == {"table"} and not request(explicit, {})


def test_claim_keeps_limitations_and_checks_them():
    task = classify(TaskRequirements(original_question="研发费用超过50万元吗？", operations={"text"},
                                     facts=(requirement("研发费用"),)))
    f = Fact(id="r", year=2021, metric="研发费用", value=45, unit="万元",
             citation=cite("研发费用45万元"))
    answer = Answer(text="正确。另有60万元", facts=(f,), limitations=("见附注",))
    fixed = resolve_claims(task, answer)
    assert fixed.text.startswith("有误") and "60万元" not in fixed.text
    assert fixed.limitations == answer.limitations
    assert check_amounts(fixed.model_copy(update={"limitations": ("另有60万元",)}), ())
    scope = ReportScope("x", (ScopedReport("123456", 2022, "v"),))
    delivery = _prepare_delivery(fixed, task, (), {}, scope)
    assert "2022年年报" in delivery.text and "重述" not in delivery.text
    original = ReportScope("x", (ScopedReport("123456", 2021, "v"),))
    assert "来源说明" not in _prepare_delivery(fixed, task, (), {}, original).text


def test_scope_refusal_preserves_possible_comparatives():
    from reportweave.application.answering.grounded import refusal
    task = TaskRequirements(original_question="研发费用", facts=(requirement("研发费用"),))
    assert refusal(task, ReportScope("x", ())).unavailable == {"r"}
    assert not refusal(task, ReportScope("x", (ScopedReport("123456", 2022, "v"),)))


def test_growth_direction():
    a = Answer(text="同比下降约 4.50%")
    assert not check_amounts(a, ("增长率为 -4.50%",))
    assert check_amounts(a, ("增长率为 4.50%",))
    assert check_amounts(Answer(text="同比下降 -4.50%"), ("增长率为 -4.50%",))


def test_generation_only_receives_verified_material():
    from reportweave.application.answering.grounded import generate
    from reportweave.application.answering.assembler import assemble
    from unittest.mock import Mock
    task = classify(TaskRequirements(original_question="研发费用是多少", facts=(requirement("研发费用"),)))
    f = Fact(id="r", year=2021, metric="研发费用", value=45, unit="万元", citation=cite("研发费用45万元"))
    draft = Answer(text="不可信草稿99万元", facts=(f,))
    call = Mock(return_value={"text": "研发费用为88万元"})
    preview = assemble(draft, task)
    rendered = generate(task, draft, preview, call)
    assert "45.00万元" in rendered.text and "99" not in rendered.text
    call.assert_not_called()
    analysis = task.model_copy(update={"operations": frozenset({"analyze"})})
    prose = generate(analysis, draft, preview, call)
    assert "不可信草稿" not in call.call_args.args[-1]
    assert prose.facts == draft.facts and check_amounts(prose, ())


def test_directory_and_denied_numeric_task():
    from types import SimpleNamespace
    from reportweave.application.answering.grounded import refusal
    from reportweave.application.verification.verifier import DefaultAnswerVerifier, Review
    task = TaskRequirements(original_question="列出目录，查询目标企业的研发费用", facts=(requirement("研发费用"),),
                            operations={"directory", "numeric"})
    scope = ReportScope("x", (ScopedReport("456789", 2022, "v"),))
    assert Review(task, scope, DefaultAnswerVerifier()).quick_request({}) == ("list_reports", {})
    listing = SimpleNamespace(companies=[SimpleNamespace(company_name="甲", stock_code="456789",
                                                        report_years=[2022])])
    result = refusal(task, scope, listing)
    assert result.unavailable == {"r"} and "456789" in result.text and "123456" not in result.text
