from reportweave.domain.parsed_documents import SourceLocation, TableBlock, TableCell
from reportweave.rag.offline.parsing.table_provenance import locate_table_rows


def test_unique_pdf_row_moves_to_actual_page_and_ambiguous_match_stays_unverified():
    anchor = SourceLocation(pdf_page=1, bbox=(0, 0, 100, 100))
    table = TableBlock(
        sources=(anchor,), row_count=1, column_count=3,
        cells=tuple(TableCell(row_index=0, column_index=index, text=text, source=anchor)
                    for index, text in enumerate(("营业收入", "123.45", "321.09"))),
    )
    line = ("营业收入123.45321.09", {"123.45", "321.09"}, (5, 12, 92, 22))
    result = locate_table_rows(table, 2, 1, lambda page: [line] if page == 2 else [])
    assert all(cell.source.pdf_page == 2 and cell.row_source.bbox == line[2] for cell in result.cells)
    assert result.sources[0] == anchor
    assert locate_table_rows(table, 2, 1, lambda page: [line]) == table
