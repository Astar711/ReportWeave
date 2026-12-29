"""从 PDF 文字层独立验证双年度报表的标题、单位、列序与续页边界。"""

import re
from dataclasses import dataclass
from datetime import date

from reportweave.domain.chunks import TableChunkContent
from reportweave.domain.parsed_documents import SourceLocation, TableCell
from reportweave.rag.offline.parsing.cleaning import STATEMENT_TITLE, read_unit
from reportweave.rag.offline.parsing.table_metadata import UNITS


def compact(text: str) -> str:
    return "".join(text.split()).replace("：", ":")


def boundary(text: str) -> bool:
    """同页另起表格、变更单位或期间时，之前的列定义到此为止。"""
    return bool(re.search(r"单位[:为]|币种:", text) or text.startswith(("项目", "科目", "法定代表人"))
                or text.endswith(("利润表", "现金流量表", "资产负债表"))
                or STATEMENT_TITLE.fullmatch(text) or re.search(r"(?:19|20)\d{2}年(?:度|12月31日)", text))


@dataclass(frozen=True)
class Header:
    labels: tuple[str, str]
    unit: str
    start: int  # 数据页第一条可选原行
    title_source: SourceLocation
    unit_source: SourceLocation
    cells: tuple[TableCell, ...]
    anchors: tuple[float, ...]


def _header_lines(table, labels, scope, note):
    """只接受逐列可解释的层级。调整前后、多种币种等限定不能静默丢掉。"""
    first = "项目" + ("附注" if note else "")
    if not table.header_cells:
        return [first + "".join(labels)]
    levels = {}
    for cell in sorted(table.header_cells, key=lambda c: (c.row_index, c.column_index)):
        value = compact(cell.text)
        if not value:
            continue
        if value not in {"项目", "附注", scope, scope+"数", "金额", "本期金额", "上期金额", *labels}:
            return []
        if value in labels or value in ("本期金额", "上期金额"):
            index = cell.column_index - (2 if note else 1)
            if (cell.column_span != 1 or index not in (0, 1)
                    or value not in (labels[index], ("本期金额", "上期金额")[index])):
                return []
        levels.setdefault(cell.row_index, []).append(value)
    flat = [v for level in levels.values() for v in level]
    if "".join(v for v in flat if v in ("项目", "附注")) != first or [v for v in flat if v in labels] != list(labels):
        return []
    return ["".join(level) for level in levels.values()]


def balance_dates(metadata, year):
    """只认明确的年末、上年末或本年初，拒绝将年初时点倒推为上年末。"""
    columns = sorted(metadata.columns, key=lambda c: c.column_index)[-2:]
    dates = tuple(c.as_of for c in columns)
    if (len(dates) != 2 or dates[0] != date(year, 12, 31)
            or dates[1] not in (date(year-1, 12, 31), date(year, 1, 1))
            or any(c.period_kind != "instant" or c.fiscal_year != c.as_of.year for c in columns)):
        return ()
    return dates


def verify_header(t: TableChunkContent, year: int, scope: str, kind: str, lines, tail) -> Header | None:
    """标题、单位和各层列头必须来自同一张原表。续页可以无表头或完整重复。"""
    m = t.metadata
    page = t.title_source.pdf_page
    raw = t.unit or m.measure.raw_unit or "元"
    if (UNITS.get(raw) != ("元", m.measure.multiplier) or m.measure.unit != "元"
            or m.measure.currency not in (None, "CNY") or t.currency not in (None, "CNY", "人民币")
            or m.measure.raw_unit not in (None, raw) or m.measure.raw_currency not in (None, "人民币", "CNY")):
        return None
    if kind == "资产负债表":
        labels = tuple(f"{d.year}年{d.month}月{d.day}日" for d in balance_dates(m, year))
        if not labels:
            return None
    else:
        labels = tuple(f"{y}年度" for y in (year, year-1))
    expected = _header_lines(t, labels, scope, len(m.columns) == 4)
    texts = [compact(line[0]) for line in lines]
    title = compact(t.title)
    if not expected or texts.count(title) != 1:
        return None
    start = texts.index(title)
    positions = [i for i in range(len(lines)) if texts[i:i+len(expected)] == expected]
    if len(positions) != 1 or not 2 <= positions[0]-start <= 6:
        return None
    first = positions[0]
    end = first + len(expected)
    # 资产负债表常在计量单位前列出编制单位。仅忽略单独一行的编制主体，不吞掉混在一起的单位。
    units = [(i, s) for i, s in enumerate(texts[start+1:first], start+1)
             if "单位" in s and not (s.startswith("编制单位:") and s.count("单位") == 1)]
    if len(units) != 1:
        return None
    unit_index, unit = units[0]
    match = read_unit(unit)
    if (not match or match[0] != raw or match[1] not in (None, "人民币")
            or (m.measure.currency or t.currency) and match[1] != "人民币"
            or any(STATEMENT_TITLE.fullmatch(s) or "币种:" in s for s in texts[start+1:first] if s != unit)):
        return None

    def source(i):
        return SourceLocation(pdf_page=page, bbox=lines[i][2])

    levels = sorted({c.row_index for c in t.header_cells if c.text.strip()})
    cells = tuple(c.model_copy(update={"source": source(first+levels.index(c.row_index))})
                  for c in t.header_cells if c.text.strip())
    # 年份词框同时用于缺失行坐标的同页表和跨页表。无坐标时沿用已核验行的原始证明。
    anchors = tuple((w[0]+w[2])/2 for line in lines[first:end] if len(line) >= 4 for w in line[3]
                    if re.match(rf"^(?:{year}|{year-1})(?:年|$)", w[4]))
    if len(anchors) != 2 or anchors[1]-anchors[0] <= 10:
        anchors = ()
    offset = end
    if t.continuation_of:
        link = t.continuation_of
        if (not link.bbox or link.pdf_page != page or link.bbox[3] < 600 or not tail or not cells
                or any(not lines[i][2] for i in [start, unit_index, *range(first, end)])
                or any(len(line) < 4 for line in lines[first:end]) or any(len(line) < 4 for line in tail)
                or not t.unit_source or t.unit_source.pdf_page not in (page, page+1)
                or any(boundary(text) for text in texts[end:])):
            return None
        # 核对年份所在的真实横坐标，防止调换列、错接其他版面。
        if not anchors:
            return None
        current = [compact(line[0]) for line in tail]
        offset = 0
        if tail[0][2][1] < 60 and current[0].endswith(("年度报告全文", "年度报告", "年度报告摘要")):
            offset = 1
        if offset == len(tail) or tail[offset][2][1] > 120:
            return None
        if read_unit(current[offset]) == match:
            offset += 1
        elif t.unit_source.pdf_page != page:
            return None
        if current[offset:offset+len(expected)] == expected:
            offset += len(expected)
        elif any(c.source.pdf_page != page for c in t.header_cells):
            return None
    return Header(labels, unit, offset, source(start), source(unit_index), cells, anchors)
