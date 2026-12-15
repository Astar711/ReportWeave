"""提供与 PyMuPDF 基线并列的三个解析器适配入口。

DoclingParser 调用本地 SDK。MinerUParser 和 DeepDocParser 导入对应引擎
已导出的结构化结果。三者均转换为 ReportWeave 的解析块。
"""

import json
import logging
from functools import cached_property
from html.parser import HTMLParser
from pathlib import Path
from pydantic import ValidationError

from reportweave.domain.parsed_documents import SourceLocation, TableBlock, TableCell, TextBlock


class DoclingParser:
    """使用 Docling 本地 SDK，并保留模型给出的单元格坐标。"""

    def __init__(self, *, ocr: bool = True):
        self.ocr = ocr

    @cached_property
    def converter(self):
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        options = PdfPipelineOptions(do_ocr=self.ocr, do_table_structure=True)
        return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})

    def parse(self, pdf_path: Path):
        result = self.converter.convert(pdf_path)
        if result.status.value != "success":
            raise ValueError(f"Docling 状态为 {result.status.value}，错误：{result.errors}")
        document = result.document

        def location(page, bbox=None):
            if bbox is None:
                return SourceLocation(pdf_page=page)
            bbox = bbox.to_top_left_origin(document.pages[page].size.height)
            return SourceLocation(pdf_page=page, bbox=bbox.as_tuple())

        blocks = []
        for item, _ in document.iterate_items():
            sources = tuple(location(p.page_no, p.bbox) for p in getattr(item, "prov", ()))
            if not sources:
                continue
            if hasattr(item, "data") and hasattr(item.data, "table_cells"):
                if len({source.pdf_page for source in sources}) != 1:
                    logging.warning("Docling %s: 无法确认多页表格的逐格页码 %s", pdf_path.name, sources)
                    continue
                page = sources[0].pdf_page
                cells = tuple(TableCell(
                    row_index=c.start_row_offset_idx, column_index=c.start_col_offset_idx,
                    row_span=c.row_span, column_span=c.col_span, text=c.text,
                    is_header=c.column_header, source=location(page, c.bbox),
                ) for c in item.data.table_cells)
                if cells:
                    repaired = _repair_docling_spans(cells)
                    try:
                        blocks.append(TableBlock(row_count=item.data.num_rows, column_count=item.data.num_cols,
                                                 sources=sources, cells=repaired))
                    except ValidationError as error:
                        logging.warning("Docling %s 第 %s 页跳过无法确认的表格 %s: %s",
                                        pdf_path.name, page, item.self_ref, error.errors(include_input=False))
                        continue
                    if repaired != cells:
                        logging.warning("Docling %s 第 %s 页修正跨行跨度 %s", pdf_path.name, page, item.self_ref)
            elif getattr(item, "text", "").strip():
                kind = "heading" if str(item.label) in {"title", "section_header"} else "paragraph"
                blocks.append(TextBlock(kind=kind, text=item.text, source=sources[0]))
        return tuple(blocks)


def _repair_docling_spans(cells):
    """使用独立末行及不重叠的文字框判断可缩短的跨度。"""
    by_start = {(c.row_index, c.column_index): c for c in cells}
    repaired = []
    for cell in cells:
        last_row = cell.row_index + cell.row_span - 1
        follower = by_start.get((last_row, cell.column_index))
        box = cell.source.bbox
        if (cell.row_span > 1 and cell.column_span == 1 and follower is not None
                and follower.row_span == follower.column_span == 1 and box
                and follower.source.bbox and cell.text.strip() and follower.text.strip()
                and box[3] < follower.source.bbox[1]):
            cell = cell.model_copy(update={"row_span": cell.row_span - 1})
        repaired.append(cell)
    return tuple(repaired)


class _TableHTML(HTMLParser):
    """读取 MinerU 表格 HTML 的文字和跨度，忽略其余标记。"""

    def __init__(self, source):
        super().__init__()
        self.source = source
        self.row = -1
        self.col = 0
        self.cells = []
        self.covered = set()
        self.conflicting_spans = False
        self.active = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row += 1
            self.col = 0
        elif tag in {"td", "th"} and self.row >= 0:
            while (self.row, self.col) in self.covered:
                self.col += 1
            spans = dict(attrs)
            self.active = (tag, int(spans.get("rowspan", "1")), int(spans.get("colspan", "1")), [])
        elif tag == "br" and self.active:
            self.active[3].append("\n")

    def handle_data(self, data):
        if self.active:
            self.active[3].append(data)

    def handle_endtag(self, tag):
        if self.active is None or tag != self.active[0]:
            return
        _, rows, cols, parts = self.active
        occupied = {(row, col) for row in range(self.row, self.row + rows)
                    for col in range(self.col, self.col + cols)}
        if self.covered.intersection(occupied):
            self.conflicting_spans = True
        self.cells.append(TableCell(row_index=self.row, column_index=self.col, row_span=rows,
                                    column_span=cols, text="".join(parts).strip(),
                                    is_header=tag == "th", source=self.source))
        self.covered.update(occupied)
        self.active = None


class MinerUParser:
    """导入同一份 PDF 的 MinerU Content List V1 导出。"""

    def __init__(self, export_path: Path, *, row_lookahead: int = 3):
        if not 0 <= row_lookahead <= 30:
            raise ValueError("逐行原页核验范围须在 0 至 30 页之间")
        self.export_path = export_path
        self.row_lookahead = row_lookahead

    def parse(self, pdf_path: Path):
        import pymupdf
        from functools import lru_cache
        from reportweave.rag.offline.parsing.table_provenance import locate_table_rows, page_text_rows

        items = json.loads(self.export_path.read_text(encoding="utf-8"))
        blocks = []
        with pymupdf.open(pdf_path) as pdf:
            @lru_cache(maxsize=32)
            def read_rows(page_number):
                return page_text_rows(pdf[page_number - 1])

            for item in items:
                index = item["page_idx"]
                if not 0 <= index < len(pdf):
                    raise ValueError(f"MinerU 导出页索引超出样页范围：{index}")
                rect = pdf[index].rect
                bbox = item.get("bbox")
                box = tuple(value * size / 1000 for value, size in zip(
                    bbox, (rect.width, rect.height, rect.width, rect.height), strict=True
                )) if bbox else None
                source = SourceLocation(pdf_page=index + 1, bbox=box)
                if item["type"] == "table":
                    body = item.get("table_body")
                    if not body:
                        continue
                    reader = _TableHTML(SourceLocation(pdf_page=index + 1))
                    reader.feed(body)
                    if reader.cells and not reader.conflicting_spans:
                        caption = item.get("table_caption") or []
                        title = caption if isinstance(caption, str) else " ".join(caption)
                        table = TableBlock(title=title or None,
                                           row_count=max(r for r, _ in reader.covered) + 1,
                                           column_count=max(c for _, c in reader.covered) + 1,
                                           cells=tuple(reader.cells), sources=(source,))
                        if self.row_lookahead:
                            table = locate_table_rows(table, len(pdf), self.row_lookahead, read_rows)
                        blocks.append(table)
                elif item.get("text", "").strip():
                    kind = "heading" if item.get("text_level") else "paragraph"
                    blocks.append(TextBlock(kind=kind, text=item["text"], source=source))
        return tuple(blocks)


class DeepDocParser:
    """导入当前 Go 版 RAGFlow 的 PDF parser JSON 项列表。"""

    def __init__(self, export_path: Path):
        self.export_path = export_path

    def parse(self, pdf_path: Path):
        items = json.loads(self.export_path.read_text(encoding="utf-8"))
        blocks = []
        for item in items:
            positions = item.get("_pdf_positions") or item.get("positions") or []
            sources = tuple(SourceLocation(pdf_page=p, bbox=(l, t, r, b))
                            for p, l, r, t, b in positions)
            if item["doc_type_kwd"] == "table":
                table = item["table"]
                if not sources and "page" in table:
                    sources = (SourceLocation(pdf_page=table["page"] + 1),)
                if len({source.pdf_page for source in sources}) != 1:
                    raise ValueError("DeepDoc 表格缺少可确认的逐格页码")
                grid = table["grid"]
                cells = tuple(TableCell(
                    row_index=r, column_index=c, text=cell["text"],
                    row_span=cell.get("row_span") or 1, column_span=cell.get("col_span") or 1,
                    is_header=r < table.get("header_rows", 0),
                    source=SourceLocation(pdf_page=sources[0].pdf_page),
                ) for r, row in enumerate(grid) for c, cell in enumerate(row) if not cell.get("covered"))
                if cells:
                    blocks.append(TableBlock(title=table.get("caption"), row_count=len(grid),
                                             column_count=max(map(len, grid)), sources=sources, cells=cells))
            elif item["doc_type_kwd"] == "text" and item.get("text", "").strip():
                if not sources:
                    raise ValueError("DeepDoc 文本项缺少来源页")
                blocks.append(TextBlock(kind="paragraph", text=item["text"], source=sources[0]))
        return tuple(blocks)
