from datetime import date

from reportweave.domain.parsed_documents import SourceLocation, TableBlock, TableCell
from reportweave.rag.offline.parsing.table_metadata import calibrate_table_metadata


def test_table_metadata_normalizes_units_and_preserves_column_evidence():
    first = SourceLocation(pdf_page=56)
    second = SourceLocation(pdf_page=57)
    table = TableBlock(
        title="3、合并资产负债表", unit="万元", sources=(first,), row_count=2, column_count=3,
        cells=tuple(TableCell(row_index=row, column_index=column, text=text, source=first, is_header=True)
                    for row, column, text in (
                        (0, 0, "项目"), (0, 1, "2025年12月31日"), (0, 2, "2024年12月31日"),
                        (1, 2, "2023年12月31日"),
                    )),
    )
    continued = TableBlock(
        title=table.title, unit=table.unit, continuation_of=first, sources=(second,),
        row_count=1, column_count=3,
        cells=(TableCell(row_index=0, column_index=1, text="100", source=second),),
    )

    head, tail = calibrate_table_metadata([table, continued])
    assert head.metadata.statement_type == "balance_sheet"
    assert head.metadata.scope == "consolidated"
    assert head.metadata.measure.model_dump(exclude_none=True) == {
        "unit": "元", "multiplier": 10000, "raw_unit": "万元",
    }
    assert head.metadata.columns[1].as_of == date(2025, 12, 31)
    assert head.metadata.columns[1].sources == (first,)
    assert head.metadata.columns[2].status == "conflict"
    assert head.metadata.columns[2].fiscal_year is None
    assert tail.metadata.columns == head.metadata.columns
    assert tail.cells[0].source == second
