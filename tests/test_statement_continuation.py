"""不依赖年报文件，覆盖清洗、切分、原行复核与事实登记。"""

from decimal import Decimal
from unittest.mock import Mock

import pytest

from reportweave.agent.tools.report_tools import _to_hit
from reportweave.application.verification.registry import FactRegistry
from reportweave.domain.chunks import Chunk
from reportweave.domain.parsed_documents import ParsedDocument, SourceLocation, TableBlock, TableCell
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.rag.offline.chunking.chunk_builder import resolve_chunk_source
from reportweave.rag.offline.chunking.rows import verified_rows
from reportweave.rag.offline.chunking.table import split_whole_table
from reportweave.rag.offline.parsing.cleaning import clean_document, read_unit


def tables(*, repeat=False, change=None, unit="万元"):
    first = SourceLocation(pdf_page=6, bbox=(40, 200, 550, 740))
    second = SourceLocation(pdf_page=7, bbox=(40, 70, 550, 500))

    def headers(page):
        return (
            TableCell(row_index=0, column_index=0, text="项目", row_span=2, source=page),
            TableCell(row_index=0, column_index=1, text="合并", column_span=2, source=page),
            TableCell(row_index=1, column_index=1, text="2025年度", source=page),
            TableCell(row_index=1, column_index=2, text="2024年度", source=page),
        )

    head = TableBlock(title="合并利润表", title_source=first, unit=unit, unit_source=first,
                      row_count=2, column_count=3, sources=(first,), cells=headers(first))
    cells = headers(second) if repeat else ()
    row = 2 if repeat else 0
    cells += tuple(TableCell(row_index=row, column_index=i, text=value, source=second, is_header=not repeat)
                   for i, value in enumerate(("五、净利润(净亏损以“一”号填列)", "12.34", "-2.50")))
    tail = TableBlock(row_count=row+1, column_count=3, sources=(second,), cells=cells)
    if change == "title":
        tail.title = "母公司利润表"
    if change == "unit":
        tail.unit = "元"
    if change == "currency":
        tail.currency = "美元"
    if change == "year":
        tail.cells[2].text = "2023年度"
    if change == "scope":
        tail.cells[1].text = "母公司"
    if change == "gap":
        second.pdf_page = 8
    if change == "layout":
        second.bbox = (90, 70, 550, 500)
    if change == "blank":
        tail.cells[-1].text = ""
    return clean_document(ParsedDocument(document_version_id="v", blocks=(head, tail))).blocks


def line(y, *words):
    return ("".join(words), set(), (40, y, 550, y+10),
            [(x, y, x+40, y+10, word) for x, word in zip((70, 290, 440), words)])


def inputs(repeat=False, unit="万元"):
    first, second = tables(repeat=repeat, unit=unit)
    draft, = split_whole_table(second, (first,), ())
    parent = Chunk(document_version_id="v", chunk_id="c", kind="table", **vars(draft))
    lines = [line(170, "合并利润表"), line(190, "单位："+unit), line(205, "项目", "合并"),
             line(220, "", "2025年度", "2024年度")]
    tail = [line(70, "项目", "合并"), line(85, "", "2025年度", "2024年度")] if repeat else []
    tail.append(line(105, "五、净利润（净亏损以“－”号填列）", "12.34", "-2.50"))
    return parent, lines, tail


@pytest.mark.parametrize("repeat", [True, False])
@pytest.mark.parametrize("unit,scale", [("元", 1), ("千元", 1000), ("万元", 10000), ("亿元", 100000000)])
def test_verified_statement_preserves_two_page_proof(repeat, unit, scale):
    parent, lines, tail = inputs(repeat, unit)
    assert parent.usage == "reference_only"
    assert parent.table.metadata.columns[1].raw_labels == ("合并", "2025年度")
    assert parent.table.metadata.measure.multiplier == scale
    assert parent.table.unit_source.pdf_page == 6
    assert len(parent.table.cells) == 3 and all(not c.is_header for c in parent.table.cells)
    assert not verified_rows(parent, 2025, lines)
    row, = verified_rows(parent, 2025, lines, tail)
    assert row.table.unit_source.bbox == lines[1][2]
    assert row.table.title_source.pdf_page == 6
    assert row.table.header_cells[-1].source.bbox == lines[3][2]
    assert len(row.table.context_sources) == 4
    store = Mock()
    for source in row.table.context_sources:
        assert resolve_chunk_source(row, source, store)[1].pdf_page == 6
    with pytest.raises(ValueError):
        resolve_chunk_source(row, SourceLocation(pdf_page=5), store)
    corrupt = row.model_dump()
    corrupt["table"]["unit_source"] = None
    with pytest.raises(ValueError, match="续表行"):
        Chunk.model_validate(corrupt)
    assert row.sources == (row.row_evidence.source,) and row.sources[0].pdf_page == 7
    assert row.row_evidence.metric == "净利润" and "－" in row.row_evidence.label
    assert row.table.metadata.measure.raw_unit == unit
    scope = ReportScope("idx", (ScopedReport("000858", 2025, "v"),))
    hits = {("v", row.chunk_id): _to_hit(row)}
    facts = FactRegistry(scope, hits).entries
    for year, raw in ((2025, "12.34"), (2024, "-2.50")):
        fact = facts[row.chunk_id, year].fact
        assert (fact.value, fact.unit, fact.metric) == (Decimal(raw)*scale, "元", "净利润")
        assert fact.citation.pdf_page == 7
    assert not FactRegistry(ReportScope("idx", ()), hits).entries


@pytest.mark.parametrize("change", ["unit", "currency", "gap", "layout", "title", "blank", "year", "scope"])
def test_do_not_inherit_ambiguous_header(change):
    _, tail = tables(change=change, repeat=change in ("year", "scope"))
    assert tail.continuation_of is None


@pytest.mark.parametrize("fault", ["years", "scope", "currency", "unit", "next_table", "repeat", "offset",
                                   "duplicate", "metric", "value", "position", "missing_title", "eps"])
def test_conflict_never_upgrades_row(fault):
    parent, lines, tail = inputs()
    if fault == "years":
        lines[3] = line(220, "", "2024年度", "2025年度")
    elif fault == "scope":
        lines[2] = line(205, "项目", "母公司")
    elif fault == "currency":
        lines[1] = line(190, "单位：万元 币种：美元")
    elif fault == "unit":
        tail.insert(0, line(70, "单位：千元"))
    elif fault == "next_table":
        tail.insert(0, line(70, "4、母公司利润表"))
    elif fault == "repeat":
        tail.insert(0, line(70, "项目", "2023年度", "2024年度"))
    elif fault == "offset":
        tail[0][3][1] = (60, 105, 100, 115, "12.34")
    elif fault == "duplicate":
        tail.extend(list(tail))
    elif fault == "metric":
        parent.table.cells[0].text = "五、综合收益总额"
    elif fault == "value":
        parent.table.cells[-1].text = "2.50"
    elif fault == "position":
        for cell in parent.table.cells:
            cell.row_source = SourceLocation(pdf_page=7, bbox=(40, 106, 550, 116))
    elif fault == "missing_title":
        lines.pop(0)
    elif fault == "eps":
        parent.table.cells[0].text = "基本每股收益"
        tail[0] = line(105, "基本每股收益", "12.34", "-2.50")
    assert not verified_rows(parent, 2025, lines, tail)


@pytest.mark.parametrize("text,expected", [
    ("单位：人民币万元", ("万元", "人民币")),
    ("金额单位: 千元 币种：人民币", ("千元", "人民币")),
    ("单位：人民币元 币种：美元", None),
    ("单位：元/股", None),
])
def test_exact_measure_declaration(text, expected):
    assert read_unit(text) == expected


def test_year_parent_propagates_to_children_without_collapsing_scopes():
    page = SourceLocation(pdf_page=6)
    cells = tuple(TableCell(row_index=r, column_index=c, column_span=span, text=value, source=page)
                  for r, c, span, value in (
                      (0, 0, 1, "项目"), (0, 1, 2, "2025年度"), (0, 3, 2, "2024年度"),
                      (1, 1, 1, "合并"), (1, 2, 1, "母公司"), (1, 3, 1, "合并"), (1, 4, 1, "母公司"),
                  ))
    table = TableBlock(title="利润表", unit="元", row_count=2, column_count=5, sources=(page,), cells=cells)
    head, = clean_document(ParsedDocument(document_version_id="v", blocks=(table,))).blocks
    assert [c.fiscal_year for c in head.metadata.columns[1:]] == [2025, 2025, 2024, 2024]
    assert head.metadata.columns[2].raw_labels == ("2025年度", "母公司")
    assert head.metadata.columns[2].sources == (page, page)
    assert head.metadata.scope is None


def test_narrow_grid_gutters_do_not_turn_the_first_data_row_into_a_header():
    def grid(page, values, head):
        y = 710 if head else 75
        boxes = [(40,45),(45,185),(185,190),(190,195),(195,340),(340,345),(345,350),(350,540)]
        if not head:
            boxes = [(40,45),(45,185),(185,190),(190,345),(345,540)]
        cells = tuple(TableCell(row_index=0, column_index=i, text=value, is_header=True,
                                source=SourceLocation(pdf_page=page, bbox=(a,y,b,y+10)))
                      for i, ((a,b), value) in enumerate(zip(boxes, values, strict=True)))
        return TableBlock(title="合并利润表" if head else None, unit="元" if head else None, cells=cells,
                          row_count=1, column_count=8, sources=(SourceLocation(pdf_page=page, bbox=(40,y,540,y+10)),))
    first = grid(6, ["", "项目", "", "", "2025 年度", "", "", "2024 年度"], True)
    second = grid(7, ["", "所得税费用", "", "12.34", "13.45"], False)
    head, tail = clean_document(ParsedDocument(document_version_id="v", blocks=(first, second))).blocks
    assert head.column_count == tail.column_count == 3
    draft, = split_whole_table(tail, (head,), ())
    assert [c.text for c in draft.table.cells] == ["所得税费用", "12.34", "13.45"]
    assert [c.source.pdf_page for c in draft.table.header_cells] == [6, 6, 6]
