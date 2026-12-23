"""核验器误判、参数语义、等价路径和修复分母。"""

from types import SimpleNamespace

import pytest

from reportweave.evaluation.dataset import load
from reportweave.evaluation.runners import measure_judge
from reportweave.evaluation.trajectory import (
    LIST,
    SEARCH,
    aggregate,
    assess_turn,
    inspect_calls,
)
from reportweave.evaluation.verifier_audit import audit, confusion
from reportweave.observability import tracing

_, FACTS, CASES = load()
BANK = {c.id: c for c in CASES}


def test_actual_rules(tmp_path):
    """正式核验入口应拦截九类受控错误。"""
    report = audit(tmp_path / "run")
    assert report["false_block"] == dict(n=16, errors=0, rate=0)
    assert report["false_accept"] == dict(n=144, errors=0, rate=0)
    assert (tmp_path / "run" / "failures.jsonl").read_bytes() == b""
    with pytest.raises(FileExistsError):
        audit(tmp_path / "run")


def test_wrong_decisions():
    """错误候选被要求修复属于已拦截，正确候选被要求修复属于误拦。"""
    scores = confusion(
        [
            dict(should_pass=True, actual="repair"),
            dict(should_pass=False, actual="pass"),
            dict(should_pass=False, actual="repair"),
            dict(should_pass=False, actual="reject"),
        ]
    )
    assert scores["false_accept"]["rate"] == 1 / 3
    assert scores["false_block"]["rate"] == 1
    assert confusion([])["false_block"]["rate"] is None


def test_tool_choices():
    """比较列可用，错公司和错年报需要标记，重复调用只在同轮计数。"""
    args = dict(query="营业收入", stock_code="000858", report_year=2024)
    calls = [
        dict(name=SEARCH, args=a)
        for a in (args, args, dict(args, stock_code="600519"), dict(args, report_year=2025), {})
    ]
    turn = dict(actions=[dict(tools=calls)])
    problems = [c["problems"] for c in inspect_calls(BANK["single-01"], turn, FACTS)]
    assert problems == [[], ["repeated_call"], ["wrong_report"], ["wrong_report"], ["invalid_args"]]
    assert "unexpected_tool" in inspect_calls(BANK["directory-01"], turn, FACTS)[0]["problems"]


def test_repair_denominator():
    """一轮多次修复最多算一次成功，单有 pass 不能掩盖业务错误。"""
    case = BANK["single-01"]
    turn = dict(
        tools=[dict(name=SEARCH, status="success")],
        decisions=[
            dict(stage="repair", status="started"),
            dict(stage="repair", status="started"),
            dict(stage="verification", status="pass"),
        ],
    )
    ok = assess_turn(case, turn, FACTS, {case.targets[0]: 1}, [])
    bad = assess_turn(case, turn, FACTS, {}, ["wrong_amount"])
    old = assess_turn(case, dict(tools=[]), FACTS, {}, ["no_delivery"])
    stats = aggregate([dict(trajectory=[ok, bad, old])])
    assert stats["repair_success"] == dict(n=2, count=1, rate=0.5)
    assert stats["required_tools"]["rate"] == 2 / 3
    assert stats["invalid_calls"]["rate"] is None


def test_revoke_without_search():
    """撤权题允许查目录后拒答。"""
    turn = dict(
        tools=[dict(name=LIST, status="success")],
        searches=[],
        actions=[dict(tools=[dict(name=LIST, args={})])],
    )
    check = assess_turn(BANK["access-03"], turn, FACTS, {}, [])
    assert all(check["steps"].values()) and not check["requests"][0]["problems"]


@pytest.mark.parametrize("priced", [False, True])
def test_judge_price(priced):
    """隔离提取和 Agent 开销，不对无报价请求补零。"""
    state = tracing.begin_task()
    state.totals.update(priced_calls=2, cost_low_usd=1.0, cost_high_usd=2.0)
    model = SimpleNamespace(calls=[])

    def invoke():
        """模拟单次评审计费。"""
        model.calls.append({"stage": "judge"})
        if priced:
            state.totals.update(priced_calls=3, cost_low_usd=1.5, cost_high_usd=3.0)
        return "pass"

    try:
        with tracing.task_scope(state):
            assert measure_judge(invoke, model)() == "pass"
    finally:
        tracing.finish_task(state, "completed")
    assert model.calls[0].get("cost_low_usd") == (0.5 if priced else None)
