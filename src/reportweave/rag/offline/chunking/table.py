"""整表、固定行数和 token 预算是并列的表格切分策略。"""

from collections import defaultdict

from reportweave.domain.chunks import TableChunkContent
from reportweave.domain.parsed_documents import TableBlock, TableCell
from reportweave.rag.offline.chunking.chunker import ChunkDraft
from reportweave.rag.offline.chunking.token_count import count_tokens


def _local_headers(table: TableBlock) -> tuple[TableCell, ...]:
    """识别本表显式表头及校准阶段确认的列标签。"""
    labels = {
        (column.column_index, label)
        for column in (table.metadata.columns if table.metadata else ())
        for label in column.raw_labels
    }
    return tuple(cell for cell in table.cells if cell.is_header or
                 (cell.row_index < 3 and (cell.column_index, cell.text) in labels))


def _resolve_table_context(
    table: TableBlock, previous_tables: tuple[TableBlock, ...],
) -> tuple[TableChunkContent, tuple[TableCell, ...]]:
    """沿已确认的续表链接找表头，保留表头和数据各自的来源。"""
    local_headers = _local_headers(table)
    ancestors = [table]
    target = table.continuation_of
    for candidate in reversed(previous_tables):
        if target is None:
            break
        if target in candidate.sources and candidate.column_count == table.column_count:
            ancestors.append(candidate)
            target = candidate.continuation_of
    header_cells = local_headers
    for ancestor in ancestors[1:]:
        if header_cells:
            break
        header_cells = _local_headers(ancestor)

    def first_value(field):
        return next((value for ancestor in ancestors if (value := getattr(ancestor, field)) is not None), None)

    context = TableChunkContent(
        title=first_value("title"), unit=first_value("unit"), currency=first_value("currency"),
        title_source=next((b.title_source for b in ancestors if b.title is not None), None),
        unit_source=next((b.unit_source for b in ancestors if b.unit is not None), None),
        header_cells=header_cells, continuation_of=table.continuation_of, metadata=first_value("metadata"),
    )
    header_positions = {(cell.row_index, cell.column_index) for cell in local_headers}
    data = tuple(sorted(
        (cell for cell in table.cells if (cell.row_index, cell.column_index) not in header_positions),
        key=lambda cell: (cell.row_index, cell.column_index),
    ))
    return context, data


def _column_labels(content: TableChunkContent) -> dict[int, list[str]]:
    labels: dict[int, list[str]] = defaultdict(list)
    for cell in content.header_cells:
        if cell.text.strip():
            for index in range(cell.column_index, cell.column_index + cell.column_span):
                if cell.text not in labels[index]:
                    labels[index].append(cell.text)
    if content.metadata:
        for column in content.metadata.columns:
            for label in column.raw_labels:
                if label not in labels[column.column_index]:
                    labels[column.column_index].append(label)
    return labels


def _render_table_rows(cells: tuple[TableCell, ...], labels: dict[int, list[str]]) -> str:
    """按同一个渲染规则生成需要计入数据预算的文本。"""
    rows: dict[int, list[str]] = defaultdict(list)
    for cell in cells:
        if cell.text.strip():
            label = " / ".join(dict.fromkeys(
                value for index in range(cell.column_index, cell.column_index + cell.column_span)
                for value in labels.get(index, ())
            ))
            rows[cell.row_index].append(f"{label}：{cell.text}" if label else cell.text)
    return "\n".join(" | ".join(values) for values in rows.values())


def table_data_tokens(content: TableChunkContent) -> int:
    """统计数据行及其列标签的 token 数。"""
    return count_tokens(_render_table_rows(content.cells, _column_labels(content)))


def _render_table_text(content: TableChunkContent) -> str:
    """在每个片段里重复表题、单位与列标题。"""
    lines = [content.title or "表格"]
    if content.unit:
        lines.append(f"单位：{content.unit}")
    if content.currency:
        lines.append(f"币种：{content.currency}")
    if content.metadata and content.metadata.period_label:
        lines.append(f"期间说明：{content.metadata.period_label}")
    labels = _column_labels(content)
    if labels:
        lines.append("表头：" + " | ".join(" / ".join(values) for _, values in sorted(labels.items())))
    if body := _render_table_rows(content.cells, labels):
        lines.append(body)
    return "\n".join(lines)


def _build_table_draft(
    table: TableBlock, context: TableChunkContent, cells: tuple[TableCell, ...],
) -> ChunkDraft:
    """优先引用单元格坐标，缺失时保留表区位置与待核验状态。"""
    content = context.model_copy(update={"cells": cells})
    sources = []
    for cell in cells:
        if not cell.text.strip():
            continue
        locations = (cell.row_source,) if cell.row_source else (cell.source,) if cell.source.bbox else tuple(
            location for location in table.sources if location.pdf_page == cell.source.pdf_page
        )
        for location in locations:
            if location not in sources:
                sources.append(location)

    measure = context.metadata.measure if context.metadata else None
    periods = {column.column_index: column.status for column in context.metadata.columns
               if column.role == "period"} if context.metadata else {}
    values = [cell for cell in cells if cell.text.strip()]
    has_period_values = any(cell.column_index in periods for cell in values)
    # 续表须回到 PDF 分别核验表头与数据页，不能因解析器提供了坐标而整块放行。
    well_supported = (not context.continuation_of and context.title and measure and measure.unit and
                      (measure.unit != "元" or measure.currency) and has_period_values
                      and all(status == "recognized" for status in periods.values())
                      and not any(column.status == "conflict" for column in context.metadata.columns)
                      and all(cell.column_span == 1 or not any(
                          index in periods for index in range(cell.column_index, cell.column_index + cell.column_span)
                      ) for cell in values)
                      and all(cell.source.bbox is not None for cell in values))
    return ChunkDraft(
        text=_render_table_text(content), sources=tuple(sources) or table.sources,
        usage="evidence" if well_supported else "reference_only", table=content,
    )


def split_whole_table(
    table: TableBlock, previous_tables: tuple[TableBlock, ...], section_path: tuple[str, ...],
) -> tuple[ChunkDraft, ...]:
    """整表策略，每张解析表生成一个证据草稿。"""
    context, cells = _resolve_table_context(table, previous_tables)
    return (_build_table_draft(table, context, cells),)


def split_by_rows(
    table: TableBlock, previous_tables: tuple[TableBlock, ...], section_path: tuple[str, ...],
    *, rows_per_chunk: int = 8,
) -> tuple[ChunkDraft, ...]:
    """行组策略，跨行合并单元格可以把行组延长至其末行。"""
    if rows_per_chunk < 1:
        raise ValueError("每个行组至少包含一行")
    context, cells = _resolve_table_context(table, previous_tables)
    if not cells:
        return (_build_table_draft(table, context, ()),)
    drafts = []
    start = 0
    end_row = cells[0].row_index + rows_per_chunk
    for index, cell in enumerate(cells):
        if cell.row_index >= end_row:
            drafts.append(_build_table_draft(table, context, cells[start:index]))
            start = index
            end_row = cell.row_index + rows_per_chunk
        end_row = max(end_row, cell.row_index + cell.row_span)
    drafts.append(_build_table_draft(table, context, cells[start:]))
    return tuple(drafts)


def split_by_token_budget(
    table: TableBlock, previous_tables: tuple[TableBlock, ...], section_path: tuple[str, ...],
    *, data_token_budget: int = 500,
) -> tuple[ChunkDraft, ...]:
    """按数据行渲染后的 token 预算合组，超限的不可分行组单独输出。"""
    if data_token_budget < 1:
        raise ValueError("数据行 token 预算必须为正")
    context, cells = _resolve_table_context(table, previous_tables)
    if not cells:
        return (_build_table_draft(table, context, ()),)
    labels = _column_labels(context)
    # 先确定不能断开的行组，跨行合并格可能把多个相邻行连在一起。
    boundaries = [0]
    end_row = cells[0].row_index
    for index, cell in enumerate(cells):
        if index and cell.row_index >= end_row:
            boundaries.append(index)
        end_row = max(end_row, cell.row_index + cell.row_span)
    boundaries.append(len(cells))

    drafts = []
    start = 0
    for left, right in zip(boundaries, boundaries[1:]):
        if left > start and count_tokens(_render_table_rows(cells[start:right], labels)) > data_token_budget:
            drafts.append(_build_table_draft(table, context, cells[start:left]))
            start = left
    drafts.append(_build_table_draft(table, context, cells[start:]))
    return tuple(drafts)
