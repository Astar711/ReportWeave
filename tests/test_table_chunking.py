from reportweave.domain.parsed_documents import SourceLocation, TableBlock, TableCell
from reportweave.rag.offline.chunking.table import split_by_rows, split_by_token_budget, split_whole_table, table_data_tokens


def test_row_group_preserves_spanning_cells_and_uses_explicit_continuation():
    head_page = SourceLocation(pdf_page=56)
    data_page = SourceLocation(pdf_page=57)
    header = TableCell(row_index=0, column_index=0, text="2025年度", source=head_page, is_header=True)
    head = TableBlock(title="合并利润表", unit="元", row_count=1, column_count=2,
                      sources=(head_page,), cells=(header,))
    spanning = TableCell(row_index=0, column_index=0, row_span=2, text="100", source=data_page)
    adjacent = TableCell(row_index=1, column_index=1, text="200", source=data_page)
    final = TableCell(row_index=2, column_index=0, text="300", source=data_page)
    continuation = TableBlock(
        row_count=3, column_count=2, sources=(data_page,), continuation_of=head_page,
        cells=(spanning, adjacent, final),
    )

    whole, = split_whole_table(continuation, (head,), ())
    first, second = split_by_rows(continuation, (head,), (), rows_per_chunk=1)
    assert whole.table.cells == (spanning, adjacent, final)
    assert first.table.cells == (spanning, adjacent)
    assert second.table.cells == (final,)
    assert first.table.header_cells == (header,)
    assert first.sources == (data_page,)
    assert first.usage == "reference_only"
    assert "合并利润表" in first.text and "2025年度：100" in first.text

    # 纵向合并的两行不可拆，即使本身超出预算也保留完整。
    groups = split_by_token_budget(continuation, (head,), (), data_token_budget=1)
    assert tuple(group.table.cells for group in groups) == ((spanning, adjacent), (final,))
    assert table_data_tokens(groups[0].table) > 1
