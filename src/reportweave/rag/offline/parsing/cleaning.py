"""清理统一解析产物中的年报版面噪声。"""

import re

from reportweave.domain.parsed_documents import ParsedBlock, ParsedDocument, TableBlock, TextBlock
from reportweave.rag.offline.parsing.inspection import find_repeated_edge_text
from reportweave.rag.offline.parsing.table_metadata import calibrate_table_metadata

STATEMENT_TITLE = re.compile(r"(?:\d+\s*[、.．]\s*)?(?:(?:合并|母公司)\s*)?(?:资产负债表|利润表|现金流量表|所有者权益变动表)")
UNIT_LINE = re.compile(
    r"(?:金额)?单位\s*[:：]\s*(亿元|万元|千元|百万元|元|亿股|万股|股|百分比|百分点|%|％)"
    r"(?:\s*币种\s*[:：]\s*(人民币|美元|港币|港元))?"
)
YEAR = re.compile(r"(?:19|20)\d{2}\s*年(?:度)?")
AMOUNT = re.compile(r"[+−－-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_TABLE_PERIOD = re.compile(r"(?:本期金额|上期金额|本年金额|上年金额|(?:19|20)\d{2}年1[—–至-]12月)")


def _period_columns(cells):
    return {cell.column_index for cell in cells
            if cell.row_index <= 2 and YEAR.fullmatch(cell.text.strip())}


def _amount_text(text: str) -> str:
    return re.sub(r"(?<=\d)[ \u00a0]+(?=[,.])|(?<=[,.])[ \u00a0]+(?=\d)", "", text.strip())


def _normalize_amounts(cells, period_columns):
    normalized = []
    for cell in cells:
        if cell.column_index in period_columns and cell.column_span == 1:
            candidate = _amount_text(cell.text)
            if candidate != cell.text.strip() and AMOUNT.fullmatch(candidate):
                cell = cell.model_copy(update={"text": candidate, "raw_text": cell.raw_text or cell.text})
        normalized.append(cell)
    return tuple(normalized)


def _clean_table(table: TableBlock, preceding: list[ParsedBlock]) -> TableBlock:
    source = table.sources[0]
    title, unit, currency = table.title, table.unit, table.currency
    title_source, unit_source = table.title_source, table.unit_source
    period_label, period_source = table.period_label, table.period_source
    caption_unit = UNIT_LINE.fullmatch((title or "").strip())
    if caption_unit:
        unit, currency = unit or caption_unit[1], currency or caption_unit[2]
        unit_source, title, title_source = unit_source or source, None, None
    if title is None or unit is None or period_label is None:
        for block in reversed(preceding):
            if not isinstance(block, TextBlock) or block.source.pdf_page != source.pdf_page:
                break
            if source.bbox and block.source.bbox:
                gap = source.bbox[1] - block.source.bbox[3]
                if gap > 85:
                    break
                if block.source.bbox[1] > source.bbox[1] + 5:
                    continue
            text = block.text.strip()
            if period_label is None and source.bbox and block.source.bbox and _TABLE_PERIOD.fullmatch(
                "".join(text.split())
            ):
                period_label, period_source = text, block.source
            match = UNIT_LINE.fullmatch(text)
            if match and unit is None:
                unit, currency, unit_source = match[1], currency or match[2], block.source
            if STATEMENT_TITLE.fullmatch(text):
                if title is None:
                    title, title_source = text, block.source
                break

    cells = table.cells
    rows, columns = table.row_count, table.column_count
    first_row = [cell for cell in cells if cell.row_index == 0 and cell.text.strip()]
    if len(first_row) == 1 and all(cell.row_span == 1 for cell in cells if cell.row_index == 0):
        metadata = UNIT_LINE.fullmatch(first_row[0].text.strip())
        if metadata and rows > 1 and (unit is None or metadata[1] == unit):
            unit, currency = unit or metadata[1], currency or metadata[2]
            unit_source = unit_source or first_row[0].source
            cells = tuple(cell.model_copy(update={"row_index": cell.row_index - 1})
                          for cell in cells if cell.row_index > 0)
            rows -= 1
            removed = first_row[0]
            column = removed.column_index
            if columns > 1 and not any(
                cell.column_index <= column < cell.column_index + cell.column_span
                and (cell.text.strip() or cell.column_span > 1) for cell in cells
            ):
                cells = tuple(cell.model_copy(update={"column_index": cell.column_index - 1})
                              if cell.column_index > column else cell
                              for cell in cells if cell.column_index != column)
                columns -= 1

    period_columns = _period_columns(cells)
    if len(period_columns) >= 2:
        cells = _normalize_amounts(cells, period_columns)
    if not title or not STATEMENT_TITLE.fullmatch(title.strip()):
        period_label = period_source = None
    return TableBlock(title=title, unit=unit, currency=currency, title_source=title_source,
                      period_label=period_label, period_source=period_source,
                      unit_source=unit_source, row_count=rows, column_count=columns,
                      sources=table.sources, cells=cells, continuation_of=table.continuation_of)


def _link_continuations(blocks: list[ParsedBlock]) -> list[ParsedBlock]:
    """关联相邻物理页的财务续表，保留各表块的独立网格及出处。"""
    previous = None
    periods = set()
    for index, block in enumerate(blocks):
        if isinstance(block, TextBlock):
            if block.kind == "heading" or STATEMENT_TITLE.fullmatch(block.text.strip()):
                previous = None
                periods = set()
            continue
        current_periods = _period_columns(block.cells)
        source = block.sources[0]
        prior_source = previous.sources[0] if previous else None
        if (previous and previous.title and STATEMENT_TITLE.fullmatch(previous.title)
                and len(previous.sources) == len(block.sources) == 1
                and source.bbox and prior_source.bbox
                and source.pdf_page == prior_source.pdf_page + 1
                and source.bbox[1] <= 120 and prior_source.bbox[3] >= 600
                and abs(source.bbox[0] - prior_source.bbox[0]) <= 15
                and abs(source.bbox[2] - prior_source.bbox[2]) <= 15
                and not block.title and not current_periods
                and block.column_count == previous.column_count and len(periods) >= 2
                and (block.unit is None or block.unit == previous.unit)
                and (block.currency is None or block.currency == previous.currency)):
            numeric_columns = {cell.column_index for cell in block.cells if cell.row_index <= 2
                               and cell.column_span == 1 and AMOUNT.fullmatch(_amount_text(cell.text))}
            if periods <= numeric_columns:
                block = block.model_copy(update={
                    "title": previous.title, "title_source": previous.title_source,
                    "unit": block.unit or previous.unit, "unit_source": block.unit_source or previous.unit_source,
                    "currency": block.currency or previous.currency, "continuation_of": prior_source,
                    "cells": _normalize_amounts(block.cells, periods),
                })
                blocks[index] = block
                current_periods = periods
        elif block.continuation_of == prior_source:
            current_periods = current_periods or periods
        previous, periods = block, current_periods
    return blocks


def clean_document(document: ParsedDocument, *, strip_headers=True, normalize_tables=True, link_tables=True) -> ParsedDocument:
    """返回清洗副本，保留表格、附注和原文位置。"""
    paragraphs = [
        block for block in document.blocks
        if isinstance(block, TextBlock) and block.kind == "paragraph"
    ]
    headers = {
        (finding.source.pdf_page, finding.source.bbox, finding.excerpt)
        for finding in find_repeated_edge_text(paragraphs)
        if finding.source.pdf_page > 1
        and finding.source.bbox is not None
        and finding.source.bbox[1] <= 60
        and "".join(finding.excerpt.split()).endswith(("年度报告", "年度报告全文", "年度报告摘要"))
    }

    blocks: list[ParsedBlock] = []
    for block in document.blocks:
        if isinstance(block, TableBlock):
            blocks.append(_clean_table(block, blocks) if normalize_tables else block)
            continue
        if not isinstance(block, TextBlock) or block.kind == "footnote":
            blocks.append(block)
            continue
        if strip_headers and block.kind == "paragraph" and (block.source.pdf_page, block.source.bbox, block.text) in headers:
            continue
        text = block.text.strip()
        if text:
            blocks.append(block.model_copy(update={"text": text}))
    return document.model_copy(update={"blocks": calibrate_table_metadata(_link_continuations(blocks) if link_tables else blocks)})
