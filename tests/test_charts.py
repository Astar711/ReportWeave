import pytest

from reportweave.application.answering.charts import chart_option
from reportweave.domain.answers import Answer, Fact


def test_safe_chart_data_and_units():
    def fact(key, unit):
        return Fact(id=key, metric="营收", value=100, unit=unit, year=2024,
                    citation=dict(document_version_id=key, chunk_id="x", pdf_page=1, quote="资料"))

    chart = dict(kind="bar", fact_ids=["a", "b"])
    for unit in ("元", "股"):
        answer = Answer(text="图", facts=[fact("a", "元"), fact("b", unit)], chart=chart)
        if unit == "股":
            with pytest.raises(ValueError):
                chart_option(answer)
        else:
            assert chart_option(answer)["series"] == [dict(name="营收", type="bar", data=["100", "100"])]


def test_growth_points_link_to_both_operands():
    """调换同一轮内的点位引用应当被拒绝。"""
    from dataclasses import replace
    from reportweave.application.answering.assembler import assemble
    from reportweave.application.verification.evidence import check_lineage
    from reportweave.domain.requirements import TaskRequirements

    facts = [Fact(id=k, metric="营收", year=y, unit="元", value=100, basis="合并", restated=False,
                  citation=dict(document_version_id=k, chunk_id="x", pdf_page=1, quote="原文"))
             for k, y in [("a", 2024), ("b", 2023)]]
    answer = Answer(text="持平", facts=facts, chart=dict(kind="line", fact_ids=["b", "a"]))
    task = TaskRequirements(original_question="趋势", facts=[
        dict(id=f.id, year=f.year, metric=f.metric, stock_code="000001", source="营收") for f in facts],
        comparisons=[dict(left="a", right="b", operation="growth")])
    delivery = assemble(answer, task)
    raw, derived = delivery.point_sources
    assert [p.id for p in raw] == ["b", "a"]
    assert derived[0].id == delivery.computation_records[0].id
    assert not check_lineage(answer, delivery, task)
    assert check_lineage(answer, replace(delivery, point_sources=(raw[::-1], derived)), task)
