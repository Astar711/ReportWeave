"""从已清洗的表题、单位和表头校准共享元数据。"""

import re
from datetime import date

from reportweave.domain.parsed_documents import (
    ParsedBlock, TableBlock, TableCell, TableColumn, TableMeasure, TableMetadata,
)


_STATEMENTS = {
    "资产负债表": "balance_sheet", "利润表": "income_statement",
    "现金流量表": "cash_flow", "所有者权益变动表": "equity_changes",
}
_TITLE = re.compile(r"(?:\d+[、.．])?(合并|母公司)?(资产负债表|利润表|现金流量表|所有者权益变动表)")
_UNITS = {
    "元": ("元", 1), "千元": ("元", 1000), "万元": ("元", 10000),
    "百万元": ("元", 1000000), "亿元": ("元", 100000000),
    "股": ("股", 1), "万股": ("股", 10000), "亿股": ("股", 100000000),
    "%": ("百分比", 1), "％": ("百分比", 1), "百分比": ("百分比", 1),
    "百分点": ("百分点", 1),
}
_CURRENCIES = {"人民币": "CNY", "美元": "USD", "港币": "HKD", "港元": "HKD"}
_YEAR = re.compile(r"((?:19|20)\d{2})年(?:度)?")
_DATE = re.compile(r"((?:19|20)\d{2})年(\d{1,2})月(\d{1,2})日")


def _compact(text: str | None) -> str:
    return "".join((text or "").split())


def _column_label(text: str, statement_type: str | None):
    """识别可直接从表头确定的含义，保留相对期间的未决状态。"""
    label = _compact(text)
    if label in {"项目", "科目", "名称"}:
        return "item", None, None, None
    if label in {"附注", "附注号", "附注编号"}:
        return "note", None, None, None
    if match := _DATE.fullmatch(label):
        try:
            period = date(*map(int, match.groups()))
        except ValueError:
            return None
        return "period", "instant", period.year, period
    if match := _YEAR.fullmatch(label):
        kind = "duration" if statement_type in {"income_statement", "cash_flow", "equity_changes"} else None
        return "period", kind, int(match[1]), None
    if label in {"期末余额", "期初余额", "本期末", "上期末", "年初余额", "年末余额"}:
        return "period", "instant", None, None
    if label in {"本期金额", "上期金额", "本期发生额", "上期发生额", "本年度", "上年度"}:
        return "period", "duration", None, None
    return None


def _columns(table: TableBlock, statement_type: str | None, inherited: TableMetadata | None) -> tuple[TableColumn, ...]:
    rows: dict[int, list[TableCell]] = {}
    for cell in table.cells:
        if cell.text.strip() and (cell.is_header or cell.row_index < 3):
            rows.setdefault(cell.row_index, []).append(cell)
    # MinerU 的表头可能没有标记。仅在已识别的财务报表中使用有明确列名的顶部行。
    inferred_row = next((index for index, cells in sorted(rows.items())
                         if statement_type and index < 3 and sum(
                             _column_label(cell.text, statement_type) is not None for cell in cells
                         ) >= 2), None)
    headers: dict[int, list[TableCell]] = {}
    for index, cells in rows.items():
        for cell in cells:
            if cell.column_span == 1 and (cell.is_header or index == inferred_row):
                headers.setdefault(cell.column_index, []).append(cell)

    prior = {column.column_index: column for column in inherited.columns} if inherited else {}
    columns = []
    for index in range(table.column_count):
        cells = headers.get(index, [])
        if not cells and index in prior:
            columns.append(prior[index])
            continue
        meanings = {meaning for cell in cells if (meaning := _column_label(cell.text, statement_type))}
        fields = {"column_index": index, "raw_labels": tuple(dict.fromkeys(c.text for c in cells)),
                  "sources": tuple(c.source for c in cells)}
        if len(meanings) == 1:
            role, kind, year, as_of = meanings.pop()
            status = "recognized" if role != "period" or (kind and year) else "unresolved"
            columns.append(TableColumn(**fields, role=role, period_kind=kind, fiscal_year=year,
                                       as_of=as_of, status=status))
        else:
            columns.append(TableColumn(**fields, status="conflict" if meanings else "unresolved"))
    return tuple(columns)


def calibrate_table_metadata(blocks: list[ParsedBlock]) -> tuple[ParsedBlock, ...]:
    """校准财务标签，并沿已确认的续表关系保留前页表头出处。"""
    calibrated = []
    previous = {}
    for block in blocks:
        if isinstance(block, TableBlock):
            title = _TITLE.fullmatch(_compact(block.title))
            statement_type = _STATEMENTS[title[2]] if title else None
            scope = {"合并": "consolidated", "母公司": "parent_company"}.get(title[1]) if title else None
            unit, multiplier = _UNITS.get(_compact(block.unit), (None, None))
            label = _compact(block.currency)
            currency = _CURRENCIES.get(label, label.upper() if label.upper() in _CURRENCIES.values() else None)
            inherited = previous.get(block.continuation_of.model_dump_json()) if block.continuation_of else None
            metadata = TableMetadata(
                statement_type=statement_type, scope=scope, raw_title=block.title, title_source=block.title_source,
                period_label=block.period_label, period_source=block.period_source,
                measure=TableMeasure(unit=unit, multiplier=multiplier, currency=currency,
                                     raw_unit=block.unit, raw_currency=block.currency, source=block.unit_source),
                columns=_columns(block, statement_type, inherited),
            )
            block = block.model_copy(update={"metadata": metadata})
            for source in block.sources:
                previous[source.model_dump_json()] = metadata
        calibrated.append(block)
    return tuple(calibrated)
