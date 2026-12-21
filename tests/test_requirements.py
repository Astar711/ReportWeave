import pytest

from reportweave.application.verification.requirements import extract_requirements, revise
from reportweave.domain.requirements import GoalRevision, TaskRequirements

NAMES = {"000858": "五粮液", "600519": "贵州茅台"}


def test_local_associations_and_goal_revisions():
    task = extract_requirements("五粮液2024年营收和贵州茅台2023年净利润，绘制柱状图", companies=NAMES)
    assert [(f.stock_code, f.year, f.metric) for f in task.facts] == [
        ("000858", 2024, "营业收入"), ("600519", 2023, "净利润")]
    assert task.chart_type == "bar"
    edits = [GoalRevision(goal="费用率", action=action, reason="根据披露调整") for action in ("add", "drop")]
    new = revise(task, edits)
    assert new.facts == task.facts and not new.active_goals and not task.revisions
    assert revise(task, edits[:1]).active_goals == {"费用率"}


def test_unclear_and_extractor_boundary():
    assert extract_requirements("那上一年呢？").ambiguities
    with pytest.raises(ValueError):
        extract_requirements("原问", extractor=lambda *_: TaskRequirements(original_question="改写"))


def test_shared_metric_preserves_mention_order():
    task = extract_requirements("比较贵州茅台和五粮液2024年的营收差额", companies=NAMES)
    assert [f.stock_code for f in task.facts] == ["600519", "000858"]
    assert task.comparisons[0].operation == "difference"


def test_relative_year_only_uses_supplied_history():
    from reportweave.agent.memory.session import SessionTurn

    prior = SessionTurn(run_id="r", index_version_id="i", document_version_ids={"d"},
                        question="五粮液2024年营收", answer="已核实")
    task = extract_requirements("那上一年呢？", [prior], companies=NAMES)
    assert task.facts[0].year == 2023 and task.facts[0].stock_code == "000858"


def test_report_year_and_fact_year_are_independent():
    task = extract_requirements("五粮液2025年年报中的2024年营业收入", companies=NAMES)
    assert [(r.report_year, r.year) for r in task.facts] == [(2025, 2024)]


def test_two_fiscal_columns_are_not_two_report_years():
    """同一来源年报两列被提取成重复财年时，按明确的原问恢复。"""
    question = "请用柱状图和表格展示贵州茅台2024年年报合并利润表的2023和2024两个年度的营业收入，单位元，无需计算。"
    task = TaskRequirements(original_question=question, facts=[
        dict(id=k, stock_code="600519", year=2024, metric="营业收入", source=question) for k in ("f1", "f2")])
    result = extract_requirements(question, extractor=lambda *_: task)
    assert [(f.id, f.year, f.report_year) for f in result.facts] == [("f1",2023,2024), ("f2",2024,2024)]
