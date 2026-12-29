"""只从归档 PDF 可复核的年度报表生成独立行证据，不提升整张表的权限。"""

import re
from collections import defaultdict
from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path

import pymupdf

from reportweave.domain.chunks import Chunk, RowEvidence, TableChunkContent
from reportweave.domain.parsed_documents import SourceLocation, TableCell
from reportweave.rag.offline.chunking.row_headers import boundary, compact, verify_header
from reportweave.rag.offline.parsing.table_provenance import page_text_rows


def _pdf_label(value):
    """仅在亏损填列说明内允许括号、负号的 OCR 差异，绝不修改数字或科目主体。"""
    value = compact(value).replace("(", "（").replace(")", "）")
    return re.sub(r"（((?:净)?亏损(?:总额)?以)“[一−－-]”号填列）$", r"（\1“－”号填列）", value)


def _in_cells(cells, words, anchors):
    """同页缺少整行框时，独立单元格框必须与金额词框、原始列头同时吻合。"""
    boxes = [c.source.bbox for c in cells]
    if (not all(boxes) or len(words) < 3 or any(a[2] > b[0] + 1 for a, b in zip(boxes, boxes[1:]))):
        return False
    for box, word in zip((boxes[0], *boxes[-2:]), (words[0], *words[-2:])):
        if not (box[0] <= (word[0]+word[2])/2 <= box[2] and box[1] <= (word[1]+word[3])/2 <= box[3]):
            return False
    return all(box[0] <= x <= box[2] for box, x in zip(boxes[-2:], anchors))


def _match_row(cells, lines, header, page, continued):
    """用完整行定位，不能用相同金额替代科目。已有锚点与原文不一致时拒绝。"""
    source = cells[0].row_source
    if any(c.column_span != 1 or c.row_span != 1 or c.row_source != source
           or c.source.pdf_page != page for c in cells):
        return None
    suffix = "".join(compact(c.text) for c in cells[1:])
    name = _pdf_label(cells[0].text)
    candidates = []
    for i in range(header.start, len(lines)):
        raw = "".join(lines[i][0].split())
        text = compact(raw)
        if boundary(text):
            break
        if not text.endswith(suffix) or _pdf_label(text[:-len(suffix)]) != name:
            continue
        candidates.append((i, raw[:-len(suffix)]))
    if len(candidates) != 1:
        return None
    i, label = candidates[0]
    if not continued and sum(compact(line[0]) == compact(lines[i][0]) for line in lines) != 1:
        return None
    location = SourceLocation(pdf_page=page, bbox=lines[i][2])
    if source and (source.pdf_page != page or source.bbox != location.bbox):
        return None
    if continued or not source:
        # 同时比较原文词序与列中心，排除数字串接及列位偏移。
        if len(lines[i]) < 4 or len(header.anchors) != 2:
            return None
        if not continued and (not header.cells or not _in_cells(cells, lines[i][3], header.anchors)):
            return None
        words = lines[i][3][-2:]
        if len(words) != 2 or any(compact(c.text) != w[4] for c, w in zip(cells[-2:], words)):
            return None
        x, y = header.anchors
        # 同页已有逐格边界。长日期的年份词偏左，不能把两年份词的中点当成真实列界。
        if continued and not (x-(y-x)/2 < (words[0][0]+words[0][2])/2 < (x+y)/2
                < (words[1][0]+words[1][2])/2 < y+(y-x)/2):
            return None
    if re.search(r"[（(]|每股|比率|比例|[%％]|股数|百分点|外币|千元|万元|亿元|美元|港元|单位|元/|元／",
                 re.sub(r"（(?:净)?亏损(?:总额)?以“[－−-]”号填列）$", "", label)):
        return None
    return location, label


def verified_rows(chunk: Chunk, year: int, lines: list, tail=None) -> list[Chunk]:
    """逐行核对授权原件。续表的表题、单位与表头在前页，唯一金额引文在数据页。"""
    t = chunk.table
    if not t or not t.metadata or not t.title or not t.title_source or chunk.usage != "reference_only":
        return []
    m = t.metadata
    scope = {"consolidated": "合并", "parent_company": "母公司"}.get(m.scope)
    kind = {"income_statement": "利润表", "cash_flow": "现金流量表", "balance_sheet": "资产负债表"}.get(m.statement_type)
    if not scope or not kind or not compact(t.title).endswith(scope + kind):
        return []
    columns = sorted(m.columns, key=lambda c: c.column_index)
    years = (year, year - 1)
    if ([c.role for c in columns] not in (["item", "period", "period"], ["item", "note", "period", "period"])
            or [c.column_index for c in columns] != list(range(len(columns)))
            or any(c.status != "recognized" for c in columns)
            or (kind != "资产负债表" and tuple(c.fiscal_year for c in columns[-2:]) != years)):
        return []
    header = verify_header(t, year, scope, kind, lines, tail)
    if not header:
        return []
    if kind == "资产负债表" and columns[-1].fiscal_year == year:
        years = (year,)
    continued = t.continuation_of is not None
    page = t.title_source.pdf_page + int(continued)
    groups = defaultdict(list)
    for cell in t.cells:
        groups[cell.row_index].append(cell)
    result = []
    multiplier = m.measure.multiplier
    for cells in groups.values():
        cells.sort(key=lambda c: c.column_index)
        if [c.column_index for c in cells] != list(range(len(columns))) or not cells[0].text.strip():
            continue
        raw = tuple(compact(c.text) for c in cells[-2:])
        fraction = r"\.\d{2}" if multiplier == 1 else r"(?:\.\d{1,2})?"
        if not all(re.fullmatch(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)" + fraction, a) for a in raw):
            continue
        matched = _match_row(cells, tail if continued else lines, header, page, continued)
        if not matched:
            continue
        source, label = matched
        amounts = raw
        if multiplier != 1:
            with localcontext() as ctx:
                ctx.prec = max(map(len, raw)) + 12
                amounts = tuple(f"{Decimal(v.replace(',', ''))*multiplier:,.2f}" for v in raw)
        row = RowEvidence(parent_chunk_id=chunk.chunk_id, label=label, years=years, amounts=amounts[:len(years)],
                          scope=scope, source=source)
        text = f"{t.title}\n{header.unit}\n"
        if continued:
            text += f"表题、单位与表头见第{page-1}页，金额见第{page}页\n"
        if multiplier != 1:
            original = " | ".join(f"{k} {v}" for k, v in zip(header.labels[:len(years)], raw))
            text += f"原列 {original}\n折合单位：元\n"
        text += label + "".join(f" | {k}：{v}" for k, v in zip(header.labels, row.amounts))
        key = sha256(("pdf-row-v1:" + row.model_dump_json() + text).encode()).hexdigest()
        anchored = tuple(c.model_copy(update={"row_source": source}) for c in cells)
        content = t.model_copy(update={"cells": anchored, "unit": "元",
                                       "title_source": header.title_source, "unit_source": header.unit_source,
                                       "header_cells": header.cells,
                                       "currency": "人民币" if "人民币" in header.unit else None})
        result.append(Chunk(chunk_id=key, document_version_id=chunk.document_version_id, kind="table",
                            text=text, section_path=chunk.section_path, sources=(source,), usage="evidence",
                            table=content, row_evidence=row))
    return result


def income_rows(chunk, year, page, lines):
    """从 PDF 文字层复核带编制单位的双列和合并、公司并列的四列利润表。"""
    texts = [compact(line[0]) for line in lines]
    pair = f"{year}年度{year-1}年度"
    combined = f"{year}年度合并及公司利润表" in texts
    title = f"{year}年度合并及公司利润表" if combined else "合并利润表"
    header = "项目附注" + pair * (2 if combined else 1)
    if texts.count(title) != 1 or texts.count(header) != 1:
        return
    start, end = texts.index(title), texts.index(header)
    if combined:
        if (texts[start+1:end] != ["(除特别注明外，金额单位为人民币千元)"]
                or texts[end+1:end+2] != ["合并合并公司公司"]):
            return
    elif (end != start+3 or texts[start+1] != f"{year}年1-12月"
          or not re.fullmatch(r"编制单位:[^:]+单位:人民币元", texts[end-1])):
        return
    # 逐列核对位置，防止空列、附注编号或公司口径被当成合并金额。
    anchors = [w[2] if combined else w[0] for w in lines[end][3] if w[4].rstrip("年度") in (str(year), str(year-1))]
    count = 4 if combined else 2
    if len(anchors) != count or any(b - a <= 10 for a, b in zip(anchors, anchors[1:])):
        return
    if combined:
        scopes = lines[end+1][3]
        # “公司”只在此并列报表、完整同序表头下对应母公司，不把普通“公司”标签当口径。
        if ([compact(w[4]) for w in scopes] != ["合并", "合并", "公司", "公司"]
                or any(abs(w[2]-x) > 6 for x, w in zip(anchors, scopes))):
            return
    parents = {compact(c.text) for c in chunk.table.cells if c.source.pdf_page == page}
    for i in range(end+1, min(end+25, len(lines))):
        text, _, box, words = lines[i]
        if "单位:" in texts[i] or texts[i].startswith("项目") or texts[i].endswith("利润表"):
            break
        label = words[0][4]
        if compact(label) not in parents or texts.count(compact(text)) != 1:
            continue
        if not re.fullmatch(r"(一、营业总收入|其中:营业收入|其中:营业成本|销售费用|管理费用)", compact(label)):
            continue
        if len(words) not in (count+1, count+2):
            continue
        if len(words) == count+2 and not re.fullmatch(r"十八\(\d+\)" if combined else r"五、\d+", words[1][4]):
            continue
        numbers = words[-count:]
        pattern = r"\d{1,3}(?:,\d{3})+" + ("" if combined else r"\.\d{2}")
        if not all(re.fullmatch(pattern, w[4]) and (abs(w[2]-x) <= 5 if combined else w[0]-5 <= x <= w[2]+5)
                   for x, w in zip(anchors, numbers)):
            continue
        source = SourceLocation(pdf_page=page, bbox=box)
        # 口径和财年同时定位。两条证据共用原行坐标，保留各自的原始列号和千元值。
        for offset, scope in ((0, "合并"), (2, "母公司")) if combined else ((0, "合并"),):
            raw = tuple(w[4] for w in numbers[offset:offset+2])
            amounts = tuple(f"{int(v.replace(',', ''))*1000:,.2f}" for v in raw) if combined else raw
            row = RowEvidence(parent_chunk_id=chunk.chunk_id, label=label, years=(year,year-1),
                              amounts=amounts, scope=scope, source=source)
            content = f"{title}（{scope}口径）\n"
            if combined:
                original = "公司" if scope == "母公司" else "合并"
                content += (f"原表人民币千元 {label} | {original}{year}年度：{raw[0]} | "
                            f"{original}{year-1}年度：{raw[1]}\n")
            content += f"单位：人民币元\n{label} | {year}年度：{amounts[0]} | {year-1}年度：{amounts[1]}"
            first = len(words) - count
            cells = tuple(TableCell(row_index=i, column_index=j, text=w[4], source=source, row_source=source)
                          for j,w in enumerate(words) if j < first or first+offset <= j < first+offset+2)
            table = TableChunkContent(title=title if not offset else f"{title}（母公司口径）",
                                      unit="元", currency="人民币", cells=cells,
                                      title_source=SourceLocation(pdf_page=page,bbox=lines[start][2]),
                                      unit_source=SourceLocation(pdf_page=page,bbox=lines[end-1][2]))
            key = sha256(("income-row-v1:"+row.model_dump_json()+content).encode()).hexdigest()
            yield Chunk(chunk_id=key, document_version_id=chunk.document_version_id, kind="table",
                        text=content, section_path=chunk.section_path, sources=(source,), usage="evidence",
                        table=table, row_evidence=row)


def enrich(chunks: tuple[Chunk, ...], pdf: Path, year: int) -> tuple[Chunk, ...]:
    """原块顺序不变，衍生行附在对应表块之后。每个 PDF 页只解析一次。"""
    if not any(chunk.table for chunk in chunks):
        return chunks
    seen = set()
    pages, result = {}, []
    with pymupdf.open(pdf) as doc:
        for chunk in chunks:
            if chunk.row_evidence:
                raise ValueError("输入已包含核验行，请使用未增强的原始切分产物")
            result.append(chunk)
            t = chunk.table
            if t and chunk.usage == "reference_only":
                for page in sorted({c.source.pdf_page for c in t.cells if c.text.strip().endswith(
                        ("营业收入","营业总收入","营业成本","销售费用","管理费用"))}):
                    if page not in pages:
                        pages[page] = page_text_rows(doc[page-1], include_words=True)
                    for item in income_rows(chunk, year, page, pages[page]):
                        anchor = (page, item.row_evidence.label, item.row_evidence.scope)
                        if anchor not in seen:
                            result.append(item)
                            seen.add(anchor)
            if not t or not t.metadata or not t.metadata.statement_type or not t.title_source:
                continue
            page = t.title_source.pdf_page
            if page not in pages:
                pages[page] = page_text_rows(doc[page-1], include_words=True)
            tail = None
            if t.continuation_of and page < len(doc):
                if page+1 not in pages:
                    pages[page+1] = page_text_rows(doc[page], include_words=True)
                tail = pages[page+1]
            result.extend(verified_rows(chunk, year, pages[page], tail))
    return tuple(result)
