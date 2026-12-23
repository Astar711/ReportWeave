"""利用 PDF 文字层核验 MinerU 合并表的部分行出处。"""

import re
from collections import defaultdict
from collections.abc import Callable

import pymupdf

from reportweave.domain.parsed_documents import SourceLocation, TableBlock


_AMOUNT = re.compile(r"[-−－]?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d+")
_PDF_AMOUNT = re.compile(r"(?<![\d.,])[-−－]?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d+(?![\d.,])")


def _amount(text: str) -> str:
    return text.replace(",", "").replace("−", "-").replace("－", "-")


def page_text_rows(page: pymupdf.Page, *, include_words=False):
    """将同一水平线附近的文字聚合，并保留原页边界框。"""
    lines = []
    for word in sorted(page.get_text("words"), key=lambda w: (w[1] + w[3], w[0])):
        center = (word[1] + word[3]) / 2
        if not lines or center - lines[-1][0] > 3:
            lines.append((center, []))
        lines[-1][1].append(word)
    rows = []
    for _, words in lines:
        words.sort(key=lambda w: w[0])
        label = "".join(w[4] for w in words)
        values = frozenset(_amount(v) for v in _PDF_AMOUNT.findall(" ".join(w[4] for w in words)))
        box = (min(w[0] for w in words), min(w[1] for w in words),
               max(w[2] for w in words), max(w[3] for w in words))
        rows.append((label, values, box, words) if include_words else (label, values, box))
    return rows


def locate_table_rows(table: TableBlock, page_count: int, lookahead: int, read_rows: Callable) -> TableBlock:
    """仅在表区及后续候选页中唯一匹配科目和多个金额时确认行来源。"""
    anchor = table.sources[0]
    if anchor.bbox is None:
        return table
    items = defaultdict(list)
    for cell in table.cells:
        if cell.text.strip():
            items[cell.row_index].append(cell)
    matches = {}
    for index, cells in items.items():
        label = "".join(cells[0].text.split())
        if len(label) < 2 or not re.search(r"[\u4e00-\u9fff]", label):
            continue
        values = {_amount(value) for cell in cells[1:] if _AMOUNT.fullmatch(value := "".join(cell.text.split()))}
        if len(values) < 2:
            continue
        candidates = []
        for page in range(anchor.pdf_page, min(page_count, anchor.pdf_page + lookahead) + 1):
            for text, amounts, box in read_rows(page):
                if page == anchor.pdf_page and not (anchor.bbox[1] - 8 <= box[1] <= anchor.bbox[3] + 8):
                    continue
                if text.startswith(label) and values <= amounts:
                    candidates.append(SourceLocation(pdf_page=page, bbox=box))
        if len(candidates) == 1:
            matches[index] = candidates[0]
    if not matches:
        return table
    extra_pages = sorted({source.pdf_page for source in matches.values()} - {s.pdf_page for s in table.sources})
    sources = table.sources + tuple(SourceLocation(pdf_page=page) for page in extra_pages)
    cells = tuple(cell.model_copy(update={
        "source": SourceLocation(pdf_page=matches[cell.row_index].pdf_page),
        "row_source": matches[cell.row_index],
    }) if cell.row_index in matches else cell for cell in table.cells)
    return TableBlock.model_validate({**table.model_dump(), "sources": sources, "cells": cells})
