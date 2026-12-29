"""财务取证的边界与反思回归，使用合成科目与本地工具回执。"""
from datetime import date
from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage

from reportweave.agent.tools.contracts import SearchReportResult
from reportweave.agent.tools.report_tools import _to_hit
from reportweave.application.verification.disclosures import check_disclosures
from reportweave.application.verification.reflection import Amend, Reflection
from reportweave.application.verification.submission import EvidenceSession
from reportweave.application.verification.verifier import DefaultAnswerVerifier, Review
from reportweave.domain.finance.ontology import Ontology
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.requirements import ComparisonRequirement
from reportweave.rag.offline.chunking.rows import verified_rows
from reportweave.rag.offline.indexing.facts import observations, row_parents
from reportweave.rag.online.financial import FinancialSession
from test_financial_index import SCOPE, sample, task
from test_statement_continuation import inputs, line


def modify(goal, **fields):
    item, = goal.facts
    return goal.model_copy(update={"facts": (item.model_copy(update=fields),)})


def replay(*chunks, status="success", query="样本成本", report_year=2025, code="000858"):
    call = dict(name="search_report_content",
                args=dict(stock_code=code, report_year=report_year, query=query, delivery_policy="explore"))
    receipt = SearchReportResult(hits=tuple(_to_hit(c) for c in chunks))
    message = ToolMessage(tool_call_id="search", status=status, content=receipt.model_dump_json())
    return SimpleNamespace(tool_exchanges=lambda: [(call, message)])


def test_configured_parent_and_suggestion_are_independent(monkeypatch):
    def concept(key, label, **kw):
        return dict(id=key, label=label, statement="income_statement", **kw)
    catalog = Ontology(version="test", concepts=[
        concept("left", "渠道甲"), concept("right", "渠道乙"),
        concept("a", "交付金额", parent="渠道甲"), concept("b", "交付金额", parent="渠道乙"),
        concept("c", "交付运费", basis="母公司")], ambiguous={})
    monkeypatch.setattr("reportweave.rag.online.financial.ontology", lambda: catalog)
    session = FinancialSession("ontology", SCOPE, task("交付额"))
    assert session.hints == {"0": ("交付金额",)}
    assert not session.concepts and session.task.facts[0].metric == "交付额"
    assert not catalog.suggest("交付金额", None) and not catalog.suggest("交付额", None, 0)
    goal = modify(task("交付金额", question="请从渠道乙那栏核对交付金额"), parent="渠道乙")
    session.replan(goal)
    assert session.concepts["0"].id == "b" and not session.hints
    session.replan(modify(goal, parent="渠道甲"))
    assert session.conflicts == {"0"} and not session.concepts


def test_revision_replans_without_losing_other_slots_or_provenance():
    goal = task("研发开销", "营业收入")
    review = Review(goal, SCOPE, DefaultAnswerVerifier())
    plan = review.financial = FinancialSession("ontology", SCOPE, goal)
    session = review.session = EvidenceSession("incremental", SCOPE)
    plan.matches.update({"0": ("v", "old"), "1": ("v", "good")})
    plan.returned.update(plan.matches.values())
    session.saved.update({"0": object(), "1": object()})
    session.refs["E1"] = ("v", "old")
    review.search_feedback = "旧目标的提示"
    change = goal.facts[0].model_copy(update={"metric": "研发费用"})
    Reflection("revise").revise(review, Amend(replacements=[change], reason="按原义核对"))
    assert review.task is plan.task and plan.concepts["0"].label == "研发费用"
    assert plan.matches == {"1": ("v", "good")} and plan.returned == {("v", "good")}
    assert list(session.saved) == ["1"] and session.refs["E1"] == ("v", "old")
    assert not review.search_feedback and not review.fast_path and not review.task.structured


@pytest.mark.parametrize("change", [dict(parent=None), dict(disclosure=None), dict(as_of=None),
                                     dict(basis="母公司"), dict(report_year=2024)])
def test_revision_cannot_drop_constraints(change):
    goal = modify(task("指标"), parent="上级", disclosure="annual", as_of=date(2025, 12, 31))
    review = Review(goal, SCOPE, DefaultAnswerVerifier())
    patch = Amend(replacements=modify(goal, **change).facts, reason="尝试移除限定")
    with pytest.raises(ValueError):
        Reflection("revise").revise(review, patch)
    assert review.task == goal


def test_wrong_parent_still_readable_but_not_suggested():
    data = sample()
    child = data.chunks[-1]
    child.row_parent = row_parents(data)[child.chunk_id]
    session = EvidenceSession("incremental", SCOPE)
    run = replay(child)
    assert not session.refresh(run, task("营业总收入项下的利息收入"))
    assert session.refs == {"E1": ("v", child.chunk_id)}
    assert session.refresh(run, task("财务费用项下的利息收入"))["0"][0][0] == "E1"


@pytest.mark.parametrize("mode", ["off", "facts", "ontology"])
def test_revising_comparison_source_invalidates_implicit_prior(mode):
    goal = task("营业收入", "营业收入")
    current, prior = goal.facts
    prior = prior.model_copy(update=dict(year=2024, report_year=None))
    pair = ComparisonRequirement(left="0", right="1", operation="growth")
    goal = goal.model_copy(update=dict(facts=(current, prior), comparisons=(pair,)))
    review = Review(goal, SCOPE, DefaultAnswerVerifier())
    if mode != "off":
        review.financial = FinancialSession(mode, SCOPE, goal)
        review.financial.matches["1"] = ("v", "old")
    session = review.session = EvidenceSession("incremental", SCOPE)
    session.saved["1"] = object()
    review.state.verified.add("1")
    assert goal.source_years["1"] == 2025
    current = current.model_copy(update={"report_year": 2026})
    review.task = goal.model_copy(update={"facts": (current, prior)})
    review.sync_search(previous=goal)
    assert review.task.source_years["1"] == 2026
    assert not review.financial or not review.financial.matches
    assert not session.saved and not review.state.verified


def balance_table(second):
    parent, lines, tail = inputs()
    table = parent.table
    table.title = table.metadata.raw_title = "合并资产负债表"
    table.metadata.statement_type = "balance_sheet"
    labels = []
    for c, header, instant in zip(table.metadata.columns[1:], table.header_cells[-2:],
                                  (date(2025, 12, 31), second), strict=True):
        c.period_kind, c.as_of, c.fiscal_year = "instant", instant, instant.year
        header.text = f"{instant.year}年{instant.month}月{instant.day}日"
        c.raw_labels = ("合并", header.text)
        labels.append(header.text)
    lines[0] = line(170, table.title)
    lines[3] = line(220, "", *labels)
    table.cells[0].text = "存货"
    tail[0] = line(105, "存货", "12.34", "-2.50")
    return parent, lines, tail


@pytest.mark.parametrize("second,years", [(date(2025, 1, 1), (2025,)), (date(2024, 12, 31), (2025, 2024))])
def test_date_columns_do_not_relabel_opening_as_previous_close(second, years):
    parent, lines, tail = balance_table(second)
    child, = verified_rows(parent, 2025, lines, tail)
    data = sample()
    data.chunks = (parent, child)
    items = list(observations(data))
    assert tuple(item.fiscal_year for item in items) == years
    assert items[0].amount == 123400 and items[0].column == 1
    assert child.table.cells[-1].text == "-2.50"
    if second.month == 1:
        assert "-2.50" not in child.text and "-25,000.00" not in child.text
    session = EvidenceSession("incremental", SCOPE)
    run = replay(child)
    goal = modify(task("存货"), as_of=date(2025, 12, 31))
    assert session.refresh(run, goal)
    answer = session.rows.candidate(goal)
    assert not check_disclosures(goal, answer, session.hits, SCOPE).problem
    opening = modify(goal, as_of=date(2025, 1, 1))
    assert not session.refresh(run, opening)
    assert check_disclosures(opening, answer, session.hits, SCOPE).problem


@pytest.mark.parametrize("fault", ["wrong_day", "year", "pdf", "wrong_role"])
def test_unproved_dates_are_not_indexed(fault):
    parent, lines, tail = balance_table(date(2025, 1, 1))
    col = parent.table.metadata.columns[-1]
    if fault == "wrong_day":
        col.as_of = date(2025, 1, 2)
    if fault == "year":
        col.fiscal_year = 2024
    if fault == "pdf":
        lines[3] = line(220, "", "2025年12月31日", "2024年12月31日")
    if fault == "wrong_role":
        col.period_kind = "duration"
    assert not verified_rows(parent, 2025, lines, tail)


@pytest.mark.parametrize("fault", ["unsearched", "failed", "wrong_doc", "wrong_target", "wrong_year", "saved",
                                    "found", "conflict", "analysis", "partial", "mixed"])
def test_abstain_requires_search_and_cannot_replace_known_facts(fault):
    goal, run, scope = task("样本成本"), replay(), SCOPE
    if fault == "unsearched":
        run = SimpleNamespace(tool_exchanges=lambda: [])
    if fault == "failed":
        run = replay(status="error")
    if fault == "wrong_doc":
        run = replay(sample().chunks[1].model_copy(update={"document_version_id": "other"}))
    if fault == "wrong_target":
        run = replay(query="其他指标")
    if fault == "wrong_year":
        run = replay(report_year=2024)
    if fault == "conflict":
        scope = ReportScope("idx", (*SCOPE.reports, ScopedReport("000858", 2025, "copy")))
    if fault == "analysis":
        goal = goal.model_copy(update={"operations": {"numeric", "analyze"}})
    if fault == "partial":
        goal = task("样本成本", "另一项指标")
    if fault == "found":
        goal, run = task("利息收入"), replay(sample().chunks[1], query="利息收入")
    review = Review(goal, scope, DefaultAnswerVerifier())
    review.session = EvidenceSession("incremental", scope)
    review.session.refresh(run, goal)
    if fault == "saved":
        review.session.saved["0"] = object()
    patch = '{"inconclusive":true,"analysis":"任意结论"}' if fault == "mixed" else '{"inconclusive":true}'
    with pytest.raises(ValueError):
        review._submission(run, patch)
    assert review.delivery is None


def test_abstain_result_does_not_assert_zero_or_non_disclosure():
    review = Review(task("样本成本"), SCOPE, DefaultAnswerVerifier())
    review.session = EvidenceSession("incremental", SCOPE)
    run = replay(sample().chunks[1])
    review.session.refresh(run, review.task)
    assert review._submission(run, '{"inconclusive":true}') is None
    assert review.state.route == "inconclusive" and not review.delivery.facts
    assert "证据不足" in review.delivery.text and "无法据此判断" in review.delivery.text
