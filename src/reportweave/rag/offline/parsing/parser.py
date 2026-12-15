"""定义 PdfParser 接口，并提供直接读取 PDF 的 PyMuPDF 基线。

adapters.py 中的 DoclingParser、MinerUParser 和 DeepDocParser
是遵循同一接口的并列实现，由调用方选择。
"""

from pathlib import Path
from typing import Protocol

import pymupdf
from pymupdf.table import Table

from reportweave.domain.parsed_documents import (
    ParsedBlock,
    SourceLocation,
    TableBlock,
    TableCell,
    TextBlock,
)


class PdfParser(Protocol):
    """将归档 PDF 转换为 ReportWeave 的解析块。"""

    def parse(self, pdf_path: Path) -> tuple[ParsedBlock, ...]:
        """按阅读顺序返回解析块，并保留原文页序和可用坐标。"""
        ...


class PyMuPdfParser:
    """逐页提取原生文本和表格，作为后续解析器测评的基线。"""

    def parse(self, pdf_path: Path) -> tuple[ParsedBlock, ...]:
        """读取实际 PDF，按页序返回文本块和表格块。"""

        with pymupdf.open(pdf_path) as pdf:
            if not pdf.is_pdf:
                raise ValueError(f"解析器需要 PDF 文件：{pdf_path}")
            return tuple(block for page in pdf for block in self._parse_page(page))

    def _parse_page(self, page: pymupdf.Page) -> list[ParsedBlock]:
        """提取一页的原生文本与表格，再按页面坐标排序。"""

        pdf_page = page.number + 1
        positioned_blocks: list[tuple[float, float, ParsedBlock]] = []
        table_regions: list[tuple[pymupdf.Rect, str]] = []
        for table in page.find_tables().tables:
            table_block = self._parse_table(table, pdf_page)
            if table_block is not None:
                cell_text = "".join("".join(cell.text.split()) for cell in table_block.cells)
                table_regions.append((pymupdf.Rect(table.bbox), cell_text))
                positioned_blocks.append((table.bbox[1], table.bbox[0], table_block))

        for x0, y0, x1, y1, text, _, block_type in page.get_text("blocks"):
            if block_type != 0 or not text.strip():
                continue
            bbox = (x0, y0, x1, y1)
            # 仅去掉已在单元格中保留的文本，避免检测不完整时丢失原文。
            rect = pymupdf.Rect(bbox)
            compact_text = "".join(text.split())
            if any(region.contains(rect) and compact_text in content for region, content in table_regions):
                continue
            text_block = TextBlock(
                kind="paragraph",
                text=text,
                source=SourceLocation(pdf_page=pdf_page, bbox=bbox),
            )
            positioned_blocks.append((y0, x0, text_block))

        positioned_blocks.sort(key=lambda item: (item[0], item[1]))
        return [block for _, _, block in positioned_blocks]

    def _parse_table(self, table: Table, pdf_page: int) -> TableBlock | None:
        """将检测出的表格区域和单元格转换为项目模型。"""

        cells: list[TableCell] = []
        for row_index, (row, values) in enumerate(zip(table.rows, table.extract(), strict=True)):
            for column_index, (bbox, text) in enumerate(zip(row.cells, values, strict=True)):
                if bbox is None and text is None:
                    continue
                cells.append(
                    TableCell(
                        row_index=row_index,
                        column_index=column_index,
                        text=text or "",
                        source=SourceLocation(pdf_page=pdf_page, bbox=bbox),
                        is_header=row_index == 0 and not table.header.external,
                    )
                )

        if not any(cell.text.strip() for cell in cells):
            return None
        return TableBlock(
            row_count=table.row_count,
            column_count=table.col_count,
            sources=(SourceLocation(pdf_page=pdf_page, bbox=table.bbox),),
            cells=tuple(cells),
        )
