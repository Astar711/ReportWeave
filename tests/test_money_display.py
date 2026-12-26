"""金额展示的精度与取证互不替代。"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from reportweave.agent.tools.contracts import ReportSearchHit, SearchReportResult
from reportweave.application.verification.evidence import check_amounts
from reportweave.application.verification.llm import make_extractor
from reportweave.application.verification.tasks import classify
from reportweave.application.verification.verifier import DefaultAnswerVerifier
from reportweave.domain.answers import Answer, Citation, Fact
from reportweave.domain.finance.display import money_display
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.requirements import TaskRequirements


def task_for(question, unit=None):
    return classify(TaskRequirements(original_question=question, answer_mode="open", facts=[
        dict(id="f1",stock_code="123456",year=2024,metric="管理费用",unit=unit,source=question)]))


@pytest.mark.parametrize("question,source,unit,expected", [
    ("这笔换算成亿元，保留两位小数。","189163654064.64","元","1891.64亿元"),
    ("换算成亿元，两位小数。","5639300059.49","元","56.39亿元"),
    ("折算成亿元，两位小数。","9753022469.17","元","97.53亿元"),
    ("把数据用亿元展示，保留两位。","172054171890.91","元","1720.54亿元"),
    ("从元换算成亿元，精确到小数点后2位","100500000","元","1.01亿元"),
    ("按万元展示，保留2位小数","-10.05","千元","-1.01万元"),
    ("按万元展示，保留2位小数","-0.01","元","0.00万元"),
    ("单位换成亿元，保留两位","1","亿元","1.00亿元"),
    ("把金额折算成元，保留零位小数","0.00015","万元","2元"),
    ("换算成亿元","0.01","元","0.0000000001亿元"),
    ("换算成千元，保留8位小数","300000.12345","元","300.00012345千元"),
])
def test_scale_and_round_only_once(question,source,unit,expected):
    from decimal import Decimal
    fact = SimpleNamespace(unit=unit, value=Decimal(source))
    assert money_display(task_for(question)).amount(fact) == expected
    assert fact.value == Decimal(source)


@pytest.mark.parametrize("question", [
    "这笔是1.23亿元吗？","保留两位小数","原报单位为亿元","换算成万元或亿元",
    "换算成亿元，保留12位小数","折算成亿元，保留两位有效数字","请不要换算成万元",
    "换算成亿元后解释原因","换算成美元","转成亿元，截断到两位","换算成万元，保留九位",
    "计算同比增长率，原值用亿元表示","按亿元展示，保留两位或三位小数",
])
def test_no_guessing_precision_or_discarding_extra_requirements(question):
    assert money_display(task_for(question)) is None


def test_display_unit_is_not_an_evidence_constraint():
    q = "换算成亿元，保留两位小数。"
    raw = task_for(q).model_dump(mode="json")
    raw["facts"][0]["unit"] = "亿元"
    raw["operations"] = ["calculate"]
    call = Mock(return_value=json.dumps(raw))
    task = classify(make_extractor(call)(q, []))
    call.assert_called_once()
    assert task.facts[0].unit is None and task.operations == {"numeric"}
    assert task_for("原表单位应为亿元", "亿元").facts[0].unit == "亿元"
    assert money_display(task.model_copy(update={"facts":task.facts*2})) is None


def test_conversion_requires_verified_exact_fact_and_replaces_untrusted_draft():
    task = task_for("换算成亿元，保留两位小数。", "亿元")
    quote = "管理费用为100500000元"
    hit = ReportSearchHit(chunk_id="row",document_version_id="doc",text=quote,usage="evidence",
                          sources=[dict(pdf_page=9)],unit="元")
    message = SimpleNamespace(status="success", content=SearchReportResult(hits=(hit,)).model_dump_json())
    run = SimpleNamespace(tool_exchanges=lambda: [({"name":"search_report_content"},message)])
    scope = ReportScope("idx", (ScopedReport("123456",2024,"doc"),))
    citation = Citation(document_version_id="doc",chunk_id="row",pdf_page=9,quote=quote)
    fact = Fact(id="f1",year=2024,value="100500000",unit="元",metric="管理费用",citation=citation)
    draft = Answer(text="约1.00亿元，另有999万元",facts=[fact])
    compose = Mock(side_effect=AssertionError("单值换算不应再让模型计算"))
    verifier = DefaultAnswerVerifier(compose=compose)
    saved = []
    assert verifier.verify(task,draft,run,scope,prepared=saved).status == "pass"
    assert saved[0].text == "123456 2024年管理费用折合约为1.01亿元（PDF 第9页）。"
    assert saved[0].facts == (fact,) and saved[0].citations == (citation,)
    # 无用户展示约束时，核验器仍然不接受近似值。错误的结构化事实也无法靠舍入蒙混过关。
    assert check_amounts(draft.model_copy(update={"text":"约1.01亿元"}), ())
    bad = draft.model_copy(update={"facts":(fact.model_copy(update={"value":100500001}),)})
    assert verifier.verify(task,bad,run,scope).status == "repair"
    assert verifier.verify(task,draft,run,ReportScope("idx", ())).status == "repair"
