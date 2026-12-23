"""用临时公司、年度和报表验证配置驱动，不改动正式题库。"""

import json
from types import SimpleNamespace

import pymupdf
import pytest

from reportweave.evaluation.assist import draft
from reportweave.evaluation.dataset import build, load, validate_bank, write_lines
from reportweave.evaluation.experiment import select_versions
from reportweave.evaluation.generation import build_cases
from reportweave.evaluation.grading import directory_matches, grade_turn
from reportweave.infrastructure.companies import companies


def put(path, obj):
    """写入测试配置。"""
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")


@pytest.fixture
def setup_bank(tmp_path):
    """合成一家公司两份不同年份的原件和全新指标。"""
    config = tmp_path / "evaluation"
    config.mkdir()
    put(tmp_path / "companies.json", [dict(code="012345", name="示例企业", industry="测试")])
    put(
        config / "metrics.json",
        {"profit": {"label": "净利润", "basis": "合并", "section": "合并收益表", "unit": "元"}},
    )
    rules = [
        dict(scope="fact", kind="single", level=1, metrics=["profit"], question="{name}{year}年{metric}？"),
        dict(scope="pair", kind="calc", operation="difference", level=2, metrics=["profit"], question="差额"),
        dict(
            scope="mutation",
            kind="analysis",
            level=3,
            metrics=["profit"],
            question="{name}{year}年{metric}是{wrong}元吗？",
            delta=1,
            required=["有误"],
            forbidden=["确认无误"],
        ),
        dict(scope="directory", kind="directory", level=1, question="能查什么？"),
    ]
    put(config / "templates.json", dict(version=2, rules=rules))
    reports = []
    for year, value, prior in [(2018, 125, 110), (2019, 234, 125)]:
        file = f"custom-{year}.pdf"
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            for i, line in enumerate(
                [
                    f"示例企业{year}年度报告",
                    "合并收益表",
                    "单位：元",
                    f"{year} 年度 {year - 1} 年度",
                    f"净利润 {value}.00 {prior}.00",
                ]
            ):
                page.insert_text((50, 50 + i * 22), line, fontname="china-s")
            pdf.save(tmp_path / file)
        reports.append(dict(code="012345", year=year, file=file, pages={"合并收益表": 1}, metrics=["profit"]))
    write_lines(config / "reports.jsonl", reversed(reports))
    return config, tmp_path / "bank"


def test_custom_bank(setup_bank):
    """只有原文匹配才允许比较列，变异保持正确事实不变。"""
    config, out = setup_bank
    build(out, config.parent, config)
    manifest, facts, cases = load(out)
    assert len(cases) == 6 and manifest["companies"]["012345"]["name"] == "示例企业"
    fact = facts["012345_2018_profit"]
    assert len(fact["sources"]) == 2 and fact["value"] == "125.00"
    calc = next(c for c in cases if c.kind == "calc")
    assert calc.targets == ["012345_2019_profit", "012345_2018_profit"]
    negative = next(c for c in cases if c.kind == "analysis")
    assert negative.question == "示例企业2018年净利润是126.00元吗？"
    assert negative.tags == ["hard_negative"] and negative.level == 3
    versions = {doc: doc for doc in manifest["pdf"]}
    doc = "012345_2018"
    line = "净利润 | 2018年度：125.00"
    ref = dict(document_version_id=doc, pdf_page=1, chunk_id="c", quote=line)
    value = dict(metric="净利润", unit="元", year=2018, basis="合并", value="125", citation=ref, id="f1")
    chunk = dict(usage="evidence", text="合并收益表\n" + line, pages=[1])
    query = dict(doc=doc, ranks={"context": ["c"]}, chunks={"c": chunk})
    turn = dict(
        allowed=list(versions),
        answer="题中金额有误，净利润125元",
        delivery=dict(facts=[value]),
        searches=[query],
        state=dict(status="completed"),
    )
    assert not grade_turn(negative, turn, facts, versions)
    turn["answer"] = "确认无误"
    assert set(grade_turn(negative, turn, facts, versions)) == {"missing_point", "forbidden_claim"}
    with pytest.raises(FileExistsError):
        build(out, config.parent, config)


def test_gap_and_draft(setup_bank):
    """不跨缺年生成同比，不让模型修改题目划分和事实。"""
    config, out = setup_bank
    build(out, config.parent, config)
    manifest, facts, cases = load(out)
    rows = [json.loads(line) for line in (config / "reports.jsonl").read_text(encoding="utf8").splitlines()]
    rows[0]["year"] = 2021
    write_lines(config / "reports.jsonl", rows)
    assert not any(c.operation for c in build_cases(facts, config))
    model = SimpleNamespace(
        json_call=lambda *a: json.dumps(
            dict(question="解释差额", required=["下降"], split="holdout", reviewed=True)
        )
    )
    suggestion = draft(model, cases[0], facts)
    assert not suggestion["reviewed"] and suggestion["split"] == cases[0].split
    with pytest.raises(ValueError, match="跨集合"):
        validate_bank(manifest, facts, [cases[0].model_copy(update={"split": "holdout"}), *cases[1:]])


def test_different_report_years():
    """目录要逐公司检查，不能将缺失年份误算成已收录。"""
    versions = {"012345_2017": "a", "012345_2019": "b", "123456_2018": "c", "123456_2019": "d"}
    names = {"012345": {"name": "甲公司"}, "123456": {"name": "乙公司"}}
    assert directory_matches("甲公司 2017、2019；乙公司 2018至2019", versions, names)
    assert not directory_matches("甲公司 2017至2019；乙公司 2018至2019", versions, names)
    assert not directory_matches("甲公司 2017、2018；乙公司 2018至2019", versions, names)


def test_subset_and_integrity():
    """发布集合允许新增报告，旧题库不能读取新报告，校验不可绕过。"""
    reports = [
        SimpleNamespace(stock_code="012345", report_year=y, document_version_id=str(y)) for y in [2017, 2018]
    ]
    scope = SimpleNamespace(reports=reports)
    documents = SimpleNamespace(get_version=lambda v: SimpleNamespace(sha256=v))
    manifest = {"pdf": {"012345_2017": "2017"}}
    assert select_versions(scope, documents, manifest) == {"012345_2017": "2017"}
    with pytest.raises(ValueError):
        select_versions(scope, documents, {"pdf": {"012345_2017": "changed"}})
    with pytest.raises(ValueError):
        select_versions(scope, documents, {"pdf": {"012345_2020": "missing"}})
    reports.append(reports[0])
    with pytest.raises(ValueError):
        select_versions(scope, documents, manifest)


def test_duplicate_company(tmp_path):
    """禁止同一代码重复定义。"""
    path = tmp_path / "companies.json"
    put(path, [dict(code="012345", name="甲", industry="测试")] * 2)
    with pytest.raises(ValueError):
        companies(path)
