from hashlib import sha256
from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError

from reportweave.domain.documents import IdentificationEvidence, ReportIdentity, ReportType
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.rag.offline.parsing.document_parser import parse_document

from reportweave.domain.parsed_documents import (
    ParsedDocument,
    SourceLocation,
    TableBlock,
    TableCell,
    TextBlock,
)
from reportweave.rag.offline.parsing.parser import PdfParser, PyMuPdfParser


def test_parsed_document_round_trips_with_cross_page_table(tmp_path: Path) -> None:
    first_page = SourceLocation(pdf_page=56, bbox=(32, 80, 560, 730), printed_page_label="55")
    next_page = SourceLocation(pdf_page=57)
    document = ParsedDocument(
        document_version_id="report-v1",
        blocks=(
            TextBlock(kind="heading", text="合并利润表", source=first_page),
            TableBlock(
                title="合并利润表",
                unit="元",
                row_count=3,
                column_count=3,
                sources=(first_page, next_page),
                cells=(
                    TableCell(row_index=0, column_index=0, column_span=3, text="主要项目", source=first_page),
                    TableCell(row_index=1, column_index=2, text="2024 年度", source=first_page, is_header=True),
                    TableCell(row_index=2, column_index=0, text="营业收入", source=next_page),
                    TableCell(row_index=2, column_index=2, text="-1,234.50", source=next_page),
                ),
            ),
            TextBlock(kind="footnote", text="金额以人民币计量。", source=next_page),
        ),
    )
    path = tmp_path / "report-v1.json"
    path.write_text(document.model_dump_json(), encoding="utf-8")

    restored = ParsedDocument.model_validate_json(path.read_text(encoding="utf-8"))

    assert restored == document
    table = restored.blocks[1]
    assert isinstance(table, TableBlock)
    assert table.unit == "元" and table.cells[1].text == "2024 年度"
    assert table.cells[-1].text == "-1,234.50" and table.cells[-1].source.pdf_page == 57


def test_source_location_rejects_reversed_bbox() -> None:
    with pytest.raises(ValidationError, match="边界框"):
        SourceLocation(pdf_page=1, bbox=(10, 20, 5, 40))


@pytest.mark.parametrize(
    ("cell_changes", "message"),
    [
        ({"column_span": 2}, "超出表格"),
        ({"row_index": 0}, "单元格重叠"),
        ({"source": SourceLocation(pdf_page=2)}, "单元格来源页"),
    ],
)
def test_table_rejects_inconsistent_cells(cell_changes: dict[str, object], message: str) -> None:
    source = SourceLocation(pdf_page=1)
    header = TableCell(row_index=0, column_index=0, column_span=2, text="年度", source=source)
    value = {"row_index": 1, "column_index": 1, "text": "100", "source": source}

    with pytest.raises(ValidationError, match=message):
        TableBlock(
            row_count=2,
            column_count=2,
            sources=(source,),
            cells=(header, {**value, **cell_changes}),
        )


def test_pymupdf_parser_extracts_text_and_table_from_pdf(tmp_path: Path) -> None:
    pdf_path = tmp_path / "report.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((48, 40), "Income statement")
        for x in (48, 160, 270):
            page.draw_line((x, 64), (x, 118))
        for y in (64, 91, 118):
            page.draw_line((48, y), (270, y))
        page.insert_text((55, 82), "Item")
        page.insert_text((168, 82), "2024")
        page.insert_text((55, 109), "Revenue")
        page.insert_text((168, 109), "-1,234.50")
        pdf.new_page().insert_text((48, 40), "Amounts in yuan")
        pdf.save(pdf_path)

    parser: PdfParser = PyMuPdfParser()
    first, table, last = parser.parse(pdf_path)

    assert isinstance(first, TextBlock) and first.text.strip() == "Income statement"
    assert first.source.pdf_page == 1 and first.source.bbox is not None
    assert isinstance(table, TableBlock) and (table.row_count, table.column_count) == (2, 2)
    assert table.cells[1].is_header and table.cells[1].text == "2024"
    value = table.cells[-1]
    assert (value.row_index, value.column_index, value.text) == (1, 1, "-1,234.50")
    assert value.source.pdf_page == 1 and value.source.bbox is not None
    assert isinstance(last, TextBlock) and last.source.pdf_page == 2


def test_parse_document_saves_only_successful_results(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path / "catalog.sqlite3", tmp_path / "archive")
    source = tmp_path / "report.pdf"
    source.write_bytes(b"fixture for the stub parser")
    version, _ = store.register_version(
        ReportIdentity(stock_code="000858", report_year=2024, report_type=ReportType.ANNUAL_REPORT_FULL),
        source_path=source,
        sha256=sha256(source.read_bytes()).hexdigest(),
        identification_evidence=(IdentificationEvidence(pdf_page=1, excerpt="Report"),),
    )
    block = TextBlock(kind="paragraph", text="Report", source=SourceLocation(pdf_page=1, bbox=(1, 2, 3, 4)))

    class StubParser:
        def parse(self, pdf_path: Path):
            assert pdf_path == version.archive_path
            return (block,)

    class FailingParser:
        def parse(self, pdf_path: Path):
            raise ValueError("parse failed")

    output_dir = tmp_path / "parsed"
    with pytest.raises(LookupError):
        parse_document("missing", store, StubParser(), output_dir)
    assert not output_dir.exists()

    output_path = parse_document(version.version_id, store, StubParser(), output_dir)
    original_json = output_path.read_text(encoding="utf-8")
    assert ParsedDocument.model_validate_json(original_json) == ParsedDocument(
        document_version_id=version.version_id, blocks=(block,), source_sha256=version.sha256
    )
    with pytest.raises(ValueError, match="parse failed"):
        parse_document(version.version_id, store, FailingParser(), output_dir)
    assert output_path.read_text(encoding="utf-8") == original_json

def test_clean_financial_table_preserves_raw_amount_and_metadata_provenance():
    from reportweave.domain.parsed_documents import ParsedDocument, SourceLocation, TableBlock, TableCell, TextBlock
    from reportweave.rag.offline.parsing.cleaning import clean_document

    title_source = SourceLocation(pdf_page=56, bbox=(10, 10, 130, 20))
    table_source = SourceLocation(pdf_page=56, bbox=(10, 22, 140, 100))
    table = TableBlock(
        row_count=3, column_count=3, sources=(table_source,),
        cells=tuple(TableCell(row_index=row, column_index=column, text=text, source=table_source)
                    for row, column, text in (
                        (0, 0, "单位：元"), (1, 1, "2025年度"), (1, 2, "2024年度"),
                        (2, 1, "2,881,739,853. 55"), (2, 2, "1234"),
                    )),
    )
    document = ParsedDocument(document_version_id="sample", blocks=(
        TextBlock(kind="heading", text="3、合并利润表", source=title_source), table,
    ))
    cleaned = clean_document(document)
    result = cleaned.blocks[-1]
    assert (result.title, result.title_source, result.unit) == ("3、合并利润表", title_source, "元")
    assert (result.row_count, result.column_count) == (2, 2)
    assert result.cells[2].text == "2,881,739,853.55"
    assert result.cells[2].raw_text == "2,881,739,853. 55"
    assert clean_document(cleaned) == cleaned


def test_real_pdf_caption_and_cells_in_one_block():
    """真实原件回归，表前期间、单位和币种不得被混入表内数值。"""
    from reportweave.rag.core.configuration import Slicing
    from reportweave.rag.offline.pipeline import process_blocks

    path = Path("data/reports/2023-2025/600519_2025.pdf")
    if not path.exists():
        pytest.skip("本地未安装原件")
    with pymupdf.open(path) as pdf:
        blocks = PyMuPdfParser().parse_page(pdf[60])
    _, chunks = process_blocks(tuple(blocks), "a"*32, "b"*64, Slicing())
    income = next(c for c in chunks if c.table and c.table.title == "合并利润表"
                  and "168,838,102,514.79" in c.text)
    assert income.usage == "evidence"
    assert income.table.unit == "元" and income.table.currency == "人民币"
    assert income.table.metadata.measure.source.pdf_page == 61
    assert income.table.metadata.measure.source.bbox[3] < income.table.cells[0].source.bbox[1]
