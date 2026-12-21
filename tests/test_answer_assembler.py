from reportweave.application.answering.assembler import assemble
from reportweave.domain.answers import Answer, Fact
from reportweave.domain.requirements import TaskRequirements


def test_original_page_and_limitation():
    fact = Fact(id="f1", metric="营收", year=2024, value=2, unit="元",
                citation=dict(document_version_id="d", chunk_id="c", pdf_page=5, quote="营收2元"))
    answer = Answer(text="回答", facts=[fact], table=["f1"], limitations=["缺少上一年数据"])
    delivery = assemble(answer, TaskRequirements(original_question="营收"))
    assert delivery.table == (fact,) and delivery.citations == (fact.citation,)
    assert "缺少上一年数据" in delivery.text and not delivery.chart


def test_calculation_lineage_without_table():
    """跨单位换算、等值定位、旧记录兼容和篡改检测。"""
    from dataclasses import replace
    from uuid import uuid4
    from reportweave.application.conversation.turn_persistence import public_delivery
    from reportweave.application.verification.evidence import check_lineage
    from reportweave.interfaces.api.schemas.answers import HistoryView

    facts = [Fact(id=key, metric="营收", year=year, value=value, unit=unit, basis="合并", restated=False,
                  citation=dict(document_version_id=key, chunk_id="c", pdf_page=1, quote="原文"))
             for key, year, value, unit in [("a", 2024, 120, "亿元"), ("b", 2023, 1000000, "万元")]]
    task = TaskRequirements(original_question="增长率", facts=[
        dict(id=f.id, year=f.year, metric=f.metric, stock_code="000001", source="营收") for f in facts],
        comparisons=[dict(left="a", right="b", operation="growth")])
    answer = Answer(text="营收", facts=facts)
    delivery = assemble(answer, task)
    record, = delivery.computation_records
    assert record.base_value == 100 and record.result == 20 and record.unit == "%"
    assert not check_lineage(answer, delivery, task)
    bad = record.model_copy(update={"result": 21})
    assert check_lineage(answer, replace(delivery, computation_records=(bad,)), task)
    old = dict(run_id="run", conversation_id=uuid4(), status="completed", answer="旧回答",
               question="问题", created_at="2026-01-01T00:00:00Z")
    assert not HistoryView(**old).computation_records
    history = HistoryView(**old, **public_delivery(delivery))
    assert not history.table and history.facts == facts and history.computation_records == [record]


def test_verified_numeric_summary_drops_unsupported_claims():
    """核验失败的数值不能随计算正文或限制一起放行，开放式要求保留修复机会。"""
    from reportweave.application.verification.verifier import _prepare_delivery
    from reportweave.application.verification.evidence import check_amounts

    facts = [Fact(id=k, year=2024, metric="营业收入", value=v, unit="元", basis="合并",
                  citation=dict(document_version_id=k, chunk_id="c", pdf_page=1, quote="原文"))
             for k, v in (("a", 100), ("b", 80))]
    task = TaskRequirements(original_question="差额", facts=[
        dict(id=f.id, stock_code=code, year=f.year, metric=f.metric, source="差额")
        for f,code in zip(facts,("000001","000002"),strict=True)],
        comparisons=[dict(left="a", right="b", operation="difference")])
    answer = Answer(text="相差999元", limitations=["或者888元"], facts=facts, table=["a","b"])
    result = _prepare_delivery(answer, task, (), {})
    assert "20元" in result.text and "999" not in result.text and "888" not in result.text
    assert len(result.table) == 2 and len(result.citations) == 2
    complex_task = task.model_copy(update={"semantic_requirements": ("分析原因",)})
    original = _prepare_delivery(answer, complex_task, (), {})
    assert check_amounts(answer.model_copy(update={"text": original.text}), original.calculations)


def test_reader_facing_directory_and_constraints():
    """去除内部实现说明时不得删除缺报、缺页和口径风险。"""
    from reportweave.application.answering.reader_text import reader_text
    answer = Answer(text="当前可查看的年报范围如下（依据 list_reports 返回的收录清单）：两家公司。",
                    limitations=["可查范围来自 list_reports 工具返回的收录清单，该清单不含年报正文页码或段落出处，因此未生成 facts、citations 引用项。",
                                 "缺少 2022 年报。"])
    result = assemble(answer, TaskRequirements(original_question="有哪些年报？"))
    assert result.text == "当前可查看的年报范围如下：两家公司。\n\n限制：缺少 2022 年报。"
    assert "未收录" in reader_text("限制：list_reports 未收录 2022 年报。")
    assert "search_report_content" not in reader_text("通过 `search_report_content` 查询")
