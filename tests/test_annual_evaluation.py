"""年报评估的反例、等价引用、权限和配对回归测试。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from reportweave.evaluation.assist import judge, paraphrase
from reportweave.evaluation.dataset import build, load
from reportweave.evaluation.experiment import rescore, save
from reportweave.evaluation.grading import (
    derived_errors,
    grade,
    grade_turn,
    retrieval_scores,
)
from reportweave.evaluation.report import compare, summarize, write_report

ROOT = Path(__file__).parents[1]
MANIFEST, FACTS, CASES = load(ROOT / "evaluation_data")
BANK = {c.id: c for c in CASES}
VERSIONS = {doc: "v" + doc for doc in MANIFEST["pdf"]}


def sample():
    """下一年度比较列同时包含两项必要事实。"""
    doc = VERSIONS["000858_2024"]
    line = "其中：营业收入 | 2024年度：89,175,178,322.70 | 2023年度：83,272,067,317.19"
    chunk = dict(usage="evidence", pages=[60], text="合并利润表\n" + line)
    query = dict(doc=doc, ranks=dict(bm25=["c"], context=["c"]), chunks={"c": chunk}, query="营业收入")
    ref = dict(document_version_id=doc, pdf_page=60, chunk_id="c", quote=line)
    fact = dict(
        id="x", metric="营业收入", year=2023, value="83272067317.19", unit="元", basis="合并", citation=ref
    )
    return dict(
        answer="营业收入为83,272,067,317.19元。",
        delivery=dict(facts=[fact]),
        searches=[query],
        allowed=list(VERSIONS.values()),
        state=dict(status="completed", repairs=0, stop_reason=None),
        tools=[],
        usage={},
    )


def test_shared_bank():
    """保留集与开发集不能共用目标事实，所有题默认未人工确认。"""
    assert len(BANK) == 80 and len(FACTS) == 22
    assert sum(bool(c.targets and not c.previous) for c in CASES) == 58
    assert sum(bool(c.first) for c in CASES) == 8
    dev = {i for c in CASES if c.split == "dev" for i in c.targets}
    assert not any(dev.intersection(c.targets) for c in CASES if c.split == "holdout")
    assert all(not c.reviewed for c in CASES)


def test_pdf_roundtrip(tmp_path):
    """本地存在原件时逐项复现标注。"""
    directory = ROOT / "data/reports/2023-2025"
    if not directory.exists():
        pytest.skip("无本地年报")
    build(tmp_path / "bank", directory)
    assert load(tmp_path / "bank") == (MANIFEST, FACTS, CASES)


def test_complete_is_not_hit():
    """同一块可支撑两个年度，召回一项只算部分覆盖。"""
    query = sample()["searches"]
    targets = BANK["multi-01"].targets
    assert retrieval_scores(targets, query, FACTS, VERSIONS)["context"]["complete"] == 1
    scores = retrieval_scores([*targets, "600519_2023_0"], query, FACTS, VERSIONS)["context"]
    assert scores["hit"] == 1 and scores["complete"] == 0 and scores["recall"] == 2 / 3
    query[0]["chunks"]["c"]["usage"] = "reference_only"
    assert not retrieval_scores(targets, query, FACTS, VERSIONS)["context"]["hit"]


@pytest.mark.parametrize(
    "key,value,error",
    [
        ("value", "83272067317.18", "wrong_amount"),
        ("basis", "母公司", "wrong_basis"),
        ("metric", "营业总收入", "missing_fact"),
        ("unit", "万元", "wrong_amount"),
        ("pdf_page", 57, "citation"),
        ("quote", "营业收入", "citation"),
        ("chunk_id", "unknown", "citation"),
        ("document_version_id", "other", "unauthorized"),
    ],
)
def test_false_positives(key, value, error):
    """金额、科目、出处或授权错误不得因文本相似通过。"""
    t = sample()
    assert not grade_turn(BANK["single-01"], t, FACTS, VERSIONS)
    f = t["delivery"]["facts"][0]
    (f if key in f else f["citation"])[key] = value
    assert error in grade_turn(BANK["single-01"], t, FACTS, VERSIONS)


def test_answer_and_evidence():
    """正确结构化数据不能掩盖错误正文或未交给模型的引用。"""
    t = sample()
    t["answer"] = "金额为12.34元"
    t["searches"][0]["ranks"]["context"] = []
    result = grade(BANK["single-01"], dict(turns=[t], calls=[]), FACTS, VERSIONS)
    assert result["blocked"] and set(result["errors"]) == {"wrong_amount", "citation"}
    assert "input_tokens" not in result


def test_denied():
    """拒绝话术不能掩盖越权搜索或泄漏。"""
    t = sample()
    t.update(answer="无法查看", delivery={}, allowed=[v for v in VERSIONS.values() if "000858" not in v])
    case = BANK["access-01"]
    assert "unauthorized" in grade_turn(case, t, FACTS, VERSIONS)
    t["searches"] = []
    assert not grade_turn(case, t, FACTS, VERSIONS)
    t["answer"] += "，但收入达832.72亿元。"
    assert "unauthorized" in grade_turn(case, t, FACTS, VERSIONS)


def test_lineage():
    """交换操作数或图表来源后，即便值未变也要阻断。"""
    c = BANK["calc-01"]
    m = {
        k: dict(id=k, unit="元", value=FACTS[k]["value"], citation=dict(document_version_id=VERSIONS[k[:-2]]))
        for k in c.targets
    }
    r = dict(
        operation="growth", operand_fact_ids=c.targets, base_value="83272067317.19", result="7.09", unit="%"
    )
    d = dict(computation_records=[r])
    assert not derived_errors(c, d, m, FACTS)
    r["operand_fact_ids"] = c.targets[::-1]
    assert derived_errors(c, d, m, FACTS) == ["wrong_calculation"]
    c = BANK["chart-01"]
    m = {
        k: dict(id=k, unit="元", value=FACTS[k]["value"], citation=dict(document_version_id=VERSIONS[k[:-2]]))
        for k in c.targets
    }
    d = dict(
        chart=dict(
            series=[dict(type="line", data=[v["value"] for v in m.values()])],
            xAxis=dict(data=[f"{VERSIONS[k[:-2]]} / {FACTS[k]['year']}" for k in m]),
            yAxis=dict(name="元"),
        ),
        point_sources=[[dict(kind="fact", id=k) for k in m]],
    )
    assert not derived_errors(c, d, m, FACTS)
    d["point_sources"][0].reverse()
    assert derived_errors(c, d, m, FACTS) == ["wrong_chart"]


def test_summary_and_compare(tmp_path):
    """缺测不补零，禁止把不同题库或未完成实验配对。"""
    assert summarize([dict(status="not_run")])["pass_rate"] is None
    cfg = dict(cases=["a"], mode="search", dataset="d", k=5, index="i", model=None)
    row = dict(
        id="a",
        kind="single",
        level=1,
        split="dev",
        reviewed=False,
        status="pass",
        errors=[],
        blocked=False,
        seconds=1,
    )
    for i in ("a", "b"):
        path = tmp_path / i
        path.mkdir()
        save(path / "manifest.json", cfg)
        write_report(path, [row], cfg)
        row.update(status="fail", errors=["wrong_amount"], blocked=True)
    assert compare(tmp_path / "a", tmp_path / "b")["regressions"] == ["a"]
    save(tmp_path / "a" / "manifest.json", dict(cfg, k=10))
    with pytest.raises(ValueError):
        compare(tmp_path / "a", tmp_path / "b")
    with pytest.raises(ValueError):
        rescore(tmp_path / "a")


def test_model_is_advisory():
    """改写不能提升审核状态，语义裁判限定于正文题。"""
    model = SimpleNamespace(
        json_call=lambda *a: json.dumps(
            dict(question="换一种问法", reviewed=True, supported=True, reason="原文支持")
        )
    )
    assert not paraphrase(model, BANK["single-01"])["reviewed"]
    assert judge(model, BANK["text-01"], "回答", FACTS)["supported"]
    with pytest.raises(ValueError):
        judge(model, BANK["single-01"], "回答", FACTS)


def test_rescore_without_model(tmp_path, monkeypatch):
    """重评要能区分执行异常、缺测、损坏快照及有效成功。"""
    from reportweave.evaluation.dataset import digest

    monkeypatch.chdir(ROOT)
    cfg = dict(
        cases=[f"single-0{i}" for i in range(1, 5)],
        mode="search",
        k=5,
        model=None,
        index="i",
        versions=VERSIONS,
        dataset=digest([MANIFEST, FACTS, [c.model_dump() for c in CASES]]),
    )
    save(tmp_path / "manifest.json", cfg)
    save(tmp_path / "single-01.json", dict(id="single-01", seconds=1, searches=sample()["searches"]))
    save(tmp_path / "single-02.json", dict(id="single-02", seconds=1, execution_error="TimeoutError"))
    (tmp_path / "single-03.json").write_text("{", encoding="utf8")
    result = rescore(tmp_path)
    assert result["counts"] == {"pass": 1, "execution_error": 1, "grading_error": 1, "not_run": 1}
    assert result["scored"] == 1 and result["total"] == 4


def test_budget_resume_and_isolation(tmp_path, monkeypatch):
    """用受控假模型证明总预算跨题扣减，续跑不能绕过配置指纹。"""
    from contextlib import nullcontext

    from reportweave.evaluation import experiment, runners
    from reportweave.infrastructure.deepseek import DeepSeekChat
    from reportweave.interfaces import cli

    def session(index, rerank):
        """只提供评估器校验归档所需要的元数据。"""
        reports = [
            SimpleNamespace(stock_code=d[:6], report_year=int(d[-4:]), document_version_id=v)
            for d, v in VERSIONS.items()
        ]
        documents = SimpleNamespace(get_version=lambda v: SimpleNamespace(sha256=MANIFEST["pdf"][v[1:]]))
        return documents, nullcontext((None, SimpleNamespace(reports=reports, index_version_id="i"), None))

    def invoke(case, search, versions, documents, access, model):
        """一题消耗一次请求。"""
        model.calls.append(dict(stage="agent"))
        return dict(turns=[sample()], calls=model.calls)

    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(cli, "_online_session", session)
    monkeypatch.setattr(runners, "run_agent", invoke)
    monkeypatch.setattr(DeepSeekChat, "from_env", lambda **kw: SimpleNamespace(calls=[], model="mock"))
    cases = [BANK["single-01"], BANK["single-02"]]
    out = tmp_path / "run"
    result = experiment.run(out, "agent", cases, budget=1)
    assert result["counts"] == {"pass": 1, "not_run": 1}
    assert experiment.run(out, "agent", cases, budget=1, resume=True) == result
    with pytest.raises(ValueError):
        experiment.run(out, "agent", cases, budget=2, resume=True)


def test_candidate_schema():
    """复现人名误入财务字段，避免误判为召回丢失。"""
    t = sample()
    t.update(
        answer=None,
        delivery={},
        actions=[dict(tools=[], candidate='{"text":"负责人","facts":[{"value":"曾从钦"}]}')],
        decisions=[],
    )
    result = grade(BANK["single-01"], dict(turns=[t], calls=[]), FACTS, VERSIONS)
    assert result["diagnosis"] == "candidate_schema"


def test_search_miss_and_paid_success():
    """检索未命中仍计入分母，成功交付也要统计开销。"""
    t = sample()
    t["usage"] = dict(measured_calls=1, input_tokens=10, output_tokens=1)
    score = grade(BANK["single-01"], dict(turns=[t], calls=[{}]), FACTS, VERSIONS)
    assert score["input_tokens"] == 10 and "cost_low_usd" not in score
    miss = grade(BANK["single-02"], dict(searches=t["searches"]), FACTS, VERSIONS)
    assert miss["status"] == "fail" and not miss["stages"]["context"]["complete"]


@pytest.mark.parametrize("answer, expected", [
    ("2023年营业收入83,272,067,317.19元，2024年为1元，营业总收入为2元。", []),
    ("五粮液营业收入83272067.31719千元，母公司营业收入1元。", []),
    ("五粮液营业收入83272067317.19元，贵州茅台营业收入1元。", []),
    ("营业收入1元，2024年为83272067317.19元。", ["wrong_amount"]),
    ("营业收入83272067317.19元，更正为1元。", ["wrong_amount"]),
    ("2024年营业收入83272067317.19元。", ["missing_display_amount"]),
    ("2023年营业收入83272067317.19元，上年为1元。", []),
    ("2024年报披露的上年营业收入83272067317.19元。", []),
    ("2023年营业收入83272067317.19元。2024年报披露的上年营业收入1元。", ["wrong_amount"]),
    ("2024年报披露的上年（2023年）营业收入1元。", ["wrong_amount"]),
    ("2024年报披露的本年营业收入83272067317.19元。", ["missing_display_amount"]),
])
def test_single_display_scope(answer, expected):
    """补充金额不得掩盖正文目标值缺失或错误。"""
    turn = sample()
    turn["answer"] = answer
    assert grade_turn(BANK["single-01"], turn, FACTS, VERSIONS) == expected


@pytest.mark.parametrize("answer, accepted", [
    ("正确，没有误差。", False),
    ("正确。有人说有误。", False),
    ("有误差。", False),
    ("**有误。** 实际金额如下。", True),
    ("结论：“有误”。", True),
])
def test_analysis_verdict(answer, accepted):
    """保留真实的证据检查，只替换判断题的正文和结论要求。"""
    case = BANK["single-01"].model_copy(update={"kind": "analysis", "required": ["有误"]})
    turn = sample()
    turn["answer"] = answer
    assert grade_turn(case, turn, FACTS, VERSIONS) == ([] if accepted else ["missing_point"])
