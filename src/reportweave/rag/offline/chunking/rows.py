"""只从归档 PDF 可复核的年度报表生成独立行证据，不提升整张表的权限。"""

import re
from collections import defaultdict
from hashlib import sha256
from pathlib import Path

import pymupdf

from reportweave.domain.chunks import Chunk, RowEvidence
from reportweave.rag.offline.parsing.table_provenance import page_text_rows


def compact(text: str) -> str:
    """仅忽略版式空白与冒号宽度，不吞掉符号、千分位或负号。"""
    return "".join(text.split()).replace("：", ":")


def verified_rows(chunk: Chunk, year: int, lines: list) -> list[Chunk]:
    """只处理能直接在同一页核对标题、单位、两列年度与整行原文的报表。"""
    t = chunk.table
    if not t or not t.metadata or not t.title or not t.title_source or chunk.usage != "reference_only":
        return []
    m = t.metadata
    scope = {"consolidated": "合并", "parent_company": "母公司"}.get(m.scope)
    kind = {"income_statement": "利润表", "cash_flow": "现金流量表", "balance_sheet": "资产负债表"}.get(m.statement_type)
    if not scope or not kind or not compact(t.title).endswith(scope + kind):
        return []
    if m.measure.unit != "元" or m.measure.multiplier != 1 or m.measure.currency not in (None, "CNY"):
        return []
    columns = sorted(m.columns, key=lambda c: c.column_index)
    roles = [c.role for c in columns]
    if (roles not in (["item", "period", "period"], ["item", "note", "period", "period"])
            or [c.column_index for c in columns] != list(range(len(columns)))
            or any(c.status != "recognized" for c in columns)):
        return []
    years = (year, year - 1)
    if tuple(c.fiscal_year for c in columns[-2:]) != years:
        return []
    # 不依赖 OCR 的年份顺序，要求原页存在唯一同序完整表头。
    labels = [f"{y}年12月31日" if kind == "资产负债表" else f"{y}年度" for y in years]
    header = "项目" + ("附注" if "note" in roles else "") + "".join(labels)
    texts = [compact(line[0]) for line in lines]
    if texts.count(header) != 1 or texts.count(compact(t.title)) != 1:
        return []
    start, end = texts.index(compact(t.title)), texts.index(header)
    if not 1 < end - start <= 6:
        return []
    units = [s for s in texts[start+1:end] if "单位" in s]
    if units not in (["单位:元"], ["单位:元币种:人民币"]):
        return []
    if m.measure.currency and "人民币" not in units[0]:
        return []
    groups = defaultdict(list)
    for cell in t.cells:
        groups[cell.row_index].append(cell)
    result = []
    for cells in groups.values():
        cells.sort(key=lambda c: c.column_index)
        if [c.column_index for c in cells] != list(range(len(columns))):
            continue
        source = cells[0].row_source
        if not source or not source.bbox or source.pdf_page != t.title_source.pdf_page:
            continue
        if any(c.column_span != 1 or c.row_span != 1 or c.row_source != source
               or c.source.pdf_page != source.pdf_page for c in cells):
            continue
        amounts = tuple(compact(c.text) for c in cells[-2:])
        if not all(re.fullmatch(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}", a) for a in amounts):
            continue
        label = cells[0].text.strip()
        # 每股收益、比率等指标可覆盖表头的默认单位，不能按元直接放行。
        if not label or re.search(r"[（(]|每股|比率|比例|[%％]|股数|百分点|外币|万元|亿元", label):
            continue
        raw = "".join(compact(c.text) for c in cells)
        if texts.count(raw) != 1:
            continue
        pos = texts.index(raw)
        if pos <= end or lines[pos][2] != source.bbox:
            continue
        if any("单位:" in s or s.startswith("项目") or s.endswith(("利润表", "现金流量表", "资产负债表"))
               for s in texts[end+1:pos]):
            continue
        row = RowEvidence(parent_chunk_id=chunk.chunk_id, label=label, years=years, amounts=amounts,
                          scope=scope, source=source)
        # 保持行、期间与金额显式绑定。没有明示币种时不推测人民币。
        text = f"{t.title}\n{units[0]}\n{label} | {labels[0]}：{amounts[0]} | {labels[1]}：{amounts[1]}"
        key = sha256(("pdf-row-v1:" + row.model_dump_json() + text).encode()).hexdigest()
        content = t.model_copy(update={"cells": tuple(cells), "unit": "元",
                                       "currency": "人民币" if "人民币" in units[0] else None})
        result.append(Chunk(chunk_id=key, document_version_id=chunk.document_version_id, kind="table",
                            text=text, section_path=chunk.section_path, sources=(source,), usage="evidence",
                            table=content, row_evidence=row))
    return result


def enrich(chunks: tuple[Chunk, ...], pdf: Path, year: int) -> tuple[Chunk, ...]:
    """原块顺序不变，衍生行附在对应表块之后。每个 PDF 页只解析一次。"""
    if not any(c.table and c.table.metadata and c.table.metadata.statement_type for c in chunks):
        return chunks
    pages, result = {}, []
    with pymupdf.open(pdf) as doc:
        for chunk in chunks:
            if chunk.row_evidence:
                raise ValueError("输入已包含核验行，请使用未增强的原始切分产物")
            result.append(chunk)
            t = chunk.table
            if not t or not t.metadata or not t.metadata.statement_type or not t.title_source:
                continue
            page = t.title_source.pdf_page
            if page not in pages:
                pages[page] = page_text_rows(doc[page-1])
            result.extend(verified_rows(chunk, year, pages[page]))
    return tuple(result)
