import json

import pymupdf

from reportweave.rag.offline.parsing.adapters import DeepDocParser, MinerUParser


def test_mineru_maps_span_and_keeps_cell_bbox_unknown(tmp_path):
    pdf_path = tmp_path / "source.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=200, height=300)
        pdf.save(pdf_path)
    export = tmp_path / "mineru.json"
    export.write_text(json.dumps([{
        "type": "table", "page_idx": 0, "bbox": [100, 100, 900, 900],
        "table_caption": ["Table 1"],
        "table_body": "<table><tr><th colspan='2'>Year</th></tr>"
                      "<tr><td>2025</td><td>100</td></tr></table>",
    }]), encoding="utf-8")
    table, = MinerUParser(export).parse(pdf_path)
    assert table.title == "Table 1"
    assert table.sources[0].bbox == (20, 30, 180, 270)
    assert table.cells[0].column_span == 2
    assert table.cells[0].source.bbox is None
    assert (table.cells[-1].column_index, table.cells[-1].text) == (1, "100")


def test_deepdoc_maps_canonical_page_and_covered_cells(tmp_path):
    export = tmp_path / "deepdoc.json"
    export.write_text(json.dumps([{
        "doc_type_kwd": "table", "_pdf_positions": [[2, 10, 90, 20, 80]],
        "table": {"header_rows": 1, "grid": [
            [{"text": "Year", "col_span": 2}, {"text": "", "covered": True}],
            [{"text": "2025"}, {"text": "100"}],
        ]},
    }]), encoding="utf-8")
    table, = DeepDocParser(export).parse(tmp_path / "source.pdf")
    assert table.sources[0].pdf_page == 2
    assert table.sources[0].bbox == (10, 20, 90, 80)
    assert len(table.cells) == 3
    assert table.cells[0].is_header
    assert not table.cells[-1].is_header


def test_mineru_accepts_unstructured_table_regions(tmp_path):
    pdf_path = tmp_path / "source.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(pdf_path)
    export = tmp_path / "mineru.json"
    export.write_text(json.dumps([
        {"type": "table", "page_idx": 0, "bbox": [100, 200, 900, 400]},
        {"type": "text", "page_idx": 0, "text": "Annual report"},
    ]), encoding="utf-8")
    block, = MinerUParser(export).parse(pdf_path)
    assert block.text == "Annual report"


def test_docling_preserves_both_records_when_shortening_overlapping_span():
    from reportweave.domain.parsed_documents import SourceLocation, TableBlock, TableCell
    from reportweave.rag.offline.parsing.adapters import _repair_docling_spans

    upper = TableCell(row_index=22, column_index=6, row_span=2, text="至今",
                      source=SourceLocation(pdf_page=26, bbox=(327, 656, 343, 664)))
    lower = TableCell(row_index=23, column_index=6, text="至今",
                      source=SourceLocation(pdf_page=26, bbox=(327, 678, 343, 686)))
    repaired = _repair_docling_spans((upper, lower))
    table = TableBlock(row_count=27, column_count=7, sources=(upper.source,), cells=repaired)
    assert [(cell.row_index, cell.row_span, cell.text) for cell in table.cells] == [
        (22, 1, "至今"), (23, 1, "至今"),
    ]
