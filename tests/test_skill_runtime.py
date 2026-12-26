"""Portable CLI, authorization, routing, and actual ReAct tool-call tests."""

import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest
from langchain_core.messages import AIMessage
from reportweave.application.verification.verifier import DefaultAnswerVerifier
from reportweave.domain.report_scope import ReportScope
from test_turn_execution import app, ask, legacy_app


@pytest.mark.parametrize("name", ["financial-calculation", "financial-comparability"])
def test_portable(tmp_path, name):
    """Run the packaged copy with isolated Python, no ReportWeave imports."""
    from runpy import run_path
    package = run_path(str(Path(__file__).parents[1] / "scripts/package_skills.py"))["package"]
    paths = list(package(tmp_path))
    with ZipFile(next(x for x in paths if x.stem == name)) as z:
        assert len(z.namelist()) == 4
        z.extractall(tmp_path)
    base = tmp_path / name
    sample = json.loads((base / "references/examples.md").read_text(encoding="utf8").split("\x60\x60\x60json")[1].split("\x60\x60\x60")[0])

    def run():
        return subprocess.run([sys.executable, "-I", str(base / "scripts" / ("calculate.py" if name == "financial-calculation" else "reconcile.py"))],
                              cwd=tmp_path, input=json.dumps(sample), capture_output=True, text=True)
    result = run()
    assert result.returncode == 0, result.stderr
    if name == "financial-calculation":
        assert json.loads(result.stdout)["result"] == "35.00"
        sample["left"]["value"] = "0"
    else:
        assert json.loads(result.stdout)["delta_yuan"] == "8"
        sample["left"]["currency"] = "USD"
    assert run().returncode == 2


@pytest.mark.parametrize("quick", [False, True])
def test_workflow_pair(legacy_app, quick):
    service, invoke, _ = legacy_app
    service.verifier = DefaultAnswerVerifier()
    service.fast_path = quick
    invoke.side_effect = [AIMessage(content="", tool_calls=[dict(id="1", name="list_reports", args={})]),
                          AIMessage(content="000858 2024年，600519 2024年")]
    result = ask(service, "有哪些年报？")
    assert "000858" in result.answer and "600519" in result.answer
    assert result.state.model_calls == (0 if quick else 2)
    assert all(t.name != "use_skill" for t in service.model.bind_tools.call_args.args[0])


def test_omitted_text_and_followup():
    """即使提取器遗漏负责人，仍可绑定明确公司和上年。"""
    from types import SimpleNamespace
    from reportweave.application.verification.requirements import extract_requirements
    from reportweave.application.verification.tasks import classify
    from reportweave.domain.requirements import TaskRequirements
    names = {"000333": "美的集团"}
    def empty(q, history):
        return TaskRequirements(original_question=q)
    q = "美的集团2024年年报重要提示中的公司负责人是谁？"
    first = classify(extract_requirements(q, companies=names, extractor=empty))
    assert first.facts[0].kind == "text"
    follow = classify(extract_requirements("那上一年呢？", [SimpleNamespace(question=q, answer="甲", memory=None)],
                                           companies=names, extractor=empty))
    assert follow.facts[0].year == 2023 and follow.facts[0].kind == "text"


def test_wrong_comparative_value():
    """已允许的比较页不能掩盖错值。"""
    from reportweave.evaluation.grading import grade_turn
    from reportweave.evaluation.dataset import load
    root = Path(__file__).parents[1]
    path = root / "artifacts/evaluation/baseline-v2/agent"
    if not (path / "multi-07.json").exists():
        pytest.skip("无本地评估快照")
    _, facts, bank = load(root / "evaluation_data_v2")
    case = next(c for c in bank if c.id == "multi-07")
    turn = json.loads((path / "multi-07.json").read_bytes())["turns"][0]
    versions = json.loads((path / "manifest.json").read_bytes())["versions"]
    assert not grade_turn(case, turn, facts, versions)
    turn["answer"] = "仅提供数值"
    assert grade_turn(case, turn, facts, versions) == ["missing_basis_disclosure"]
    next(x for x in turn["delivery"]["facts"] if x["year"] == 2023)["value"] = "1"
    assert "wrong_amount" in grade_turn(case, turn, facts, versions)


def test_combined_task():
    from reportweave.application.verification.tasks import classify
    from reportweave.domain.requirements import TaskRequirements
    q = "2024年营业收入是否超过100亿元，计算增长率并分析原因"
    task = classify(TaskRequirements(original_question=q, facts=[
        dict(id="a", stock_code="000333", metric="营业收入", year=2024, source=q),
        dict(id="b", stock_code="000333", metric="营业收入", year=2023, source=q)],
        claims=[dict(fact_id="a", source="超过100亿元")],
        comparisons=[dict(left="a", right="b", operation="growth")]))
    assert task.operations == {"numeric", "calculate", "verify", "analyze"}
