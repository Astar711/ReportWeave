"""P1 任务、证据、计算、工作流与评分的离线验收。"""

from decimal import Decimal

import pytest

from reportweave.application.verification.tasks import classify, resolve_claims, check_text
from reportweave.application.verification.verifier import DefaultAnswerVerifier
from reportweave.domain.finance.comparison import compare
from reportweave.domain.answers import Answer, Citation, Fact, TextFact
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.requirements import TaskRequirements, FactRequirement
from test_turn_execution import app, ask

REF = Citation(document_version_id="d", chunk_id="c", pdf_page=1, quote="公司负责人甲、主管会计负责人乙")


def task(q, metric="营业成本"):
    """构造合法的提取结果。"""
    req = FactRequirement(id="f1", stock_code="000651", year=2023, source=q, metric=metric)
    return classify(TaskRequirements(original_question=q, facts=(req,)))


def fact(metric, value, key="f1"):
    """构造用于独立公式测试的输入。"""
    return Fact(id=key, metric=metric, year=2023, value=value, unit="元", basis="合并", citation=REF)


@pytest.mark.parametrize("claim,expected", [
    ("是141625449746.95元吗", "有误"), ("是141,625,549,746.95元吗", "正确"),
    ("是否超过1400亿元", "正确"), ("是否低于1000万元", "有误"),
    ("是不是约为1400亿元", "原文"),
])
def test_claim(claim, expected):
    answer = Answer(text="原文", facts=(fact("营业成本", "141625549746.95"),))
    assert resolve_claims(task("营业成本" + claim), answer).text.startswith(expected)


@pytest.mark.parametrize("name", ["甲", "乙"])
def test_role(name):
    value = TextFact(id="f1", value=name, citation=REF)
    answer = Answer(text=name, text_facts=(value,))
    scope = ReportScope("i", (ScopedReport("000651", 2023, "d"),))
    assert bool(check_text(task("公司负责人是谁", "公司负责人"), answer, scope)) == (name == "乙")


@pytest.mark.parametrize("op,a,b,result", [
    ("gross_margin", "营业收入", "营业成本", "75"),
    ("net_margin", "净利润", "营业收入", "400"),
    ("debt_ratio", "负债合计", "资产总计", "400"),
])
def test_ratios(op, a, b, result):
    left, right = fact(a, 100), fact(b, 25, "f2")
    assert compare(left, right, op) == (Decimal(result), "%")
    with pytest.raises(ValueError):
        compare(right, left, op)
    with pytest.raises(ValueError):
        compare(fact(a, 0), fact(b, 0), op)


def test_directory_workflow(app):
    service, invoke, access = app
    service.verifier = DefaultAnswerVerifier()
    result = ask(service, "有哪些年报？")
    assert result.diagnostics["route"] == "workflow"
    assert "000858" in result.answer and result.state.tool_calls == 1
    invoke.assert_not_called()


def test_registered_ratio_delivery():
    from reportweave.application.answering.assembler import assemble
    from reportweave.application.verification.evidence import check_lineage
    from reportweave.domain.requirements import ComparisonRequirement
    left, right = fact("营业收入", 100), fact("营业成本", 25, "f2")
    t = task("计算毛利率", "营业收入")
    other = t.facts[0].model_copy(update={"id": "f2", "metric": "营业成本"})
    pair = ComparisonRequirement(left="f1", right="f2", operation="gross_margin")
    t = t.model_copy(update={"facts": (*t.facts, other), "comparisons": (pair,)})
    a = Answer(text="计算如下", facts=(left, right))
    delivery = assemble(a, t)
    assert "毛利率为 75.00%" in delivery.text
    assert not check_lineage(a, delivery, t)


def test_compound_never_shortcuts():
    from reportweave.agent.workflows.quick import request
    assert request(task("0006512023年营业成本是多少？并分析原因"), {}) is None
    assert request(task("0006512023年营业成本是多少？"), {})[0] == "search_report_content"


def test_alternative_basis_scope():
    from types import SimpleNamespace
    from reportweave.evaluation.grading import reporting_basis
    case = SimpleNamespace(id="multi-07", question="合并营业成本")
    original = dict(value="141625549746.95")
    ref = dict(document_version_id="v", pdf_page=113)
    args = (case, "000651_2023_2", original, [dict(citation=ref)], "2024年年报", {"000651_2024": "v"})
    assert reporting_basis(*args)["value"] == "143953487220.05"
    ref["pdf_page"] = 116
    assert reporting_basis(*args) == original
    ref["pdf_page"] = 113
    case.question = "原报值"
    assert reporting_basis(*args) == original


@pytest.mark.parametrize("key,expected", [
    ("text-01", "方洪波"), ("analysis-09", "有误"), ("text-02", "方洪波"), ("calc-02", "9.47%"),
])
def test_snapshot_review(key, expected):
    """有本机快照时重建工具回执，使用标注需求隔离测试核验层，不发远程请求。"""
    import json
    from pathlib import Path
    from langchain_core.messages import AIMessage, ToolMessage
    from reportweave.agent.runtime.loop import RunResult
    from reportweave.agent.runtime.state import RunState
    from reportweave.agent.tools.contracts import ReportSearchHit, SearchReportResult
    from reportweave.application.verification.verifier import Review
    from reportweave.domain.requirements import ComparisonRequirement

    base = Path(__file__).parents[1]
    path = base / "artifacts/evaluation/baseline-v2/agent" / (key + ".json")
    if not path.exists():
        pytest.skip("缺少本地离线快照")
    case = next(c for c in map(json.loads, (base / "evaluation_data_v2/cases.jsonl").read_bytes().splitlines())
                if c["id"] == key)
    turn = json.loads(path.read_bytes())["turns"][0]
    snapshot = turn["actions"][-1]["candidate"]
    values = json.loads(snapshot)["facts"]
    if key == "text-01":
        values = [dict(id="f1", year=2023, metric="公司负责人", citation=json.loads(snapshot)["citations"][0])]
    query = turn["searches"][0]
    hits = []
    for chunk_id in {v["citation"]["chunk_id"] for v in values}:
        chunk = query["chunks"][chunk_id]
        row = chunk["row"]
        hits.append(ReportSearchHit(document_version_id=query["doc"], chunk_id=chunk_id,
            text=chunk["text"], row_evidence=row, usage=chunk["usage"],
            table_title=chunk["text"].splitlines()[0] if row else None, unit="元" if row else None,
            sources=[row["source"]] if row else [dict(pdf_page=chunk["pages"][0])]))
    code = case["targets"][0][:6]
    scope = ReportScope("i", (ScopedReport(code, 2023 if key in ("text-01", "analysis-09") else 2024, query["doc"]),))
    reqs = tuple(FactRequirement(stock_code=code, id=v["id"], year=v["year"], metric=v["metric"],
                                 source=case["question"]) for v in values)
    pairs = (ComparisonRequirement(left="f2", right="f1", operation="growth"),) if key == "calc-02" else ()
    task_data = classify(TaskRequirements(original_question=case["question"], facts=reqs, comparisons=pairs))
    review = Review(task_data, scope, DefaultAnswerVerifier())
    messages = (AIMessage(content="", tool_calls=[turn["actions"][0]["tools"][0]]),
                ToolMessage(content=SearchReportResult(hits=hits).model_dump_json(),
                            tool_call_id=turn["actions"][0]["tools"][0]["id"]))
    result = review(RunResult(RunState(run_id="offline"), messages, snapshot))
    assert result.status == "pass", result
    assert expected in review.delivery.text


def test_numeric_workflow_verified_and_fallback(app):
    from reportweave.domain.chunks import Chunk
    from langchain_core.messages import AIMessage

    service, invoke, _ = app
    service.verifier = DefaultAnswerVerifier()
    source = dict(pdf_page=3, bbox=[1, 2, 3, 4])
    raw = "营业收入 | 2024年度：120.00 | 2023年度：100.00"
    row = dict(parent_chunk_id="parent", label="营业收入", years=[2024, 2023],
               amounts=["120.00", "100.00"], scope="合并", source=source)
    hit = Chunk(document_version_id="a", chunk_id="row", kind="text", text=raw,
                sources=[source], usage="evidence")
    from reportweave.domain.chunks import RowEvidence, TableChunkContent
    service.search_service.return_value = [hit.model_copy(update={
        "row_evidence": RowEvidence(**row), "table": TableChunkContent(title="合并利润表", unit="元")
    })]
    service.company_names = {"000858": "五粮液"}
    q = "五粮液2024年营业收入是多少？"
    result = ask(service, q)
    assert result.answer and "120.00元" in result.answer
    assert result.state.model_calls == 0
    service.search_service.return_value = []
    invoke.return_value = AIMessage(content="未取得数据")
    result = ask(service, q, session="other")
    assert result.diagnostics["route"] == "fallback" and invoke.called
