from unittest.mock import Mock

from reportweave.domain.report_scope import ReportScope
from reportweave.application.verification.judge import ModelJudge
from reportweave.application.verification.requirements import extract_requirements
from reportweave.application.verification.verifier import DefaultAnswerVerifier
from reportweave.domain.answers import Answer
from reportweave.domain.requirements import GoalRevision


def test_goals_do_not_replace_required_facts_and_judge_only_runs_after_checks():
    run = Mock()
    run.tool_exchanges.return_value = ()
    scope = ReportScope("i", ())
    judge = Mock(return_value={"status": "repair", "issues": [{"code": "scope", "message": "未分析原因"}]})
    verifier = DefaultAnswerVerifier(ModelJudge(judge))
    task = extract_requirements("五粮液2024年营收", companies={"000858": "五粮液"})
    answer = Answer(text="只讨论了毛利率")
    assert verifier.verify(task, answer, run, scope).status == "repair"
    judge.assert_not_called()
    task = extract_requirements("分析盈利能力").model_copy(update={
        "revisions": (GoalRevision(action="add", goal="可选探索", reason="查找原因"),)})
    assert DefaultAnswerVerifier().verify(task, answer, run, scope).status == "pass"
    assert verifier.verify(task, answer, run, scope).status == "repair"
    assert "可选探索" in judge.call_args.args[0]


def test_table_repair_mentions_contract_without_echoing_candidate():
    """格式错误反馈指明字段和合法示例，不回显错误输入。"""
    from reportweave.application.verification.verifier import Review
    from reportweave.domain.requirements import TaskRequirements
    review = Review(TaskRequirements(original_question="表格"), ReportScope("idx", ()), DefaultAnswerVerifier())
    result = review(Mock(answer='{"text":"回答","table":["机密字段 | 123"]}'))
    issue = result.issues[0]
    assert result.status == "repair" and "table" in issue.message and "f1" in issue.message
    assert "机密字段" not in issue.message


def test_directory_reaches_judge_separately():
    """目录只作为范围证据，重复补查不重复发送，错误和越权回执不传给评审。"""
    import json
    from langchain_core.messages import ToolMessage
    from reportweave.agent.tools.report_tools import list_reports
    from reportweave.domain.report_scope import ScopedReport

    scope = ReportScope("idx", (ScopedReport("000858", 2024, "private-version"),))
    empty = ReportScope("idx", ())
    result = list_reports(scope, company_names={"000858": "五粮液"})
    call = {"name": "list_reports"}
    msg = ToolMessage(content=result.model_dump_json(), tool_call_id="1")
    invoke = Mock(return_value={"status": "pass"})
    verifier = DefaultAnswerVerifier(ModelJudge(invoke))

    def payload(visible, messages):
        """捕获实际发送给独立模型的 JSON。"""
        run = Mock()
        run.tool_exchanges.return_value = [(call, m) for m in messages]
        verifier.verify(extract_requirements("我能查看哪些年报"), Answer(text="可查目录"), run, visible)
        return json.loads(invoke.call_args.args[0].splitlines()[-1])

    data = payload(scope, [msg, msg])
    assert data["report_directory"] == result.model_dump(mode="json")
    assert not data["evidence"] and "private-version" not in str(data)
    assert "report_directory" not in payload(empty, [msg])
    assert "report_directory" not in payload(scope, [])
    assert "report_directory" not in payload(scope, [msg.model_copy(update={"status": "error"})])
    assert "report_directory" not in payload(scope, [msg.model_copy(update={"content": "bad"})])
    empty_msg = msg.model_copy(update={"content": list_reports(empty).model_dump_json()})
    assert payload(empty, [empty_msg])["report_directory"] == {"companies": []}
    assert "report_directory" not in payload(scope, [empty_msg])
