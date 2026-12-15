"""对统一解析产物生成供人工复核的巡检报告。"""

import re
from collections import defaultdict
from dataclasses import dataclass

from reportweave.domain.parsed_documents import ParsedDocument, SourceLocation, TableBlock, TextBlock


@dataclass(frozen=True)
class Finding:
    code: str
    source: SourceLocation
    excerpt: str


@dataclass(frozen=True)
class InspectionReport:
    document_version_id: str
    text_blocks: int
    table_blocks: int
    observed_pages: tuple[int, ...]
    findings: tuple[Finding, ...]


def inspect_document(document: ParsedDocument) -> InspectionReport:
    """统计有解析块的页，并输出可追溯的可疑项。"""
    texts = [block for block in document.blocks if isinstance(block, TextBlock)]
    tables = [block for block in document.blocks if isinstance(block, TableBlock)]
    pages = {block.source.pdf_page for block in texts}
    pages.update(source.pdf_page for table in tables for source in table.sources)
    findings = find_repeated_edge_text(texts)
    for index, block in enumerate(document.blocks):
        if isinstance(block, TableBlock):
            findings.extend(_inspect_table(block, document.blocks[max(0, index - 2):index]))
    return InspectionReport(document.document_version_id, len(texts), len(tables),
                            tuple(sorted(pages)), tuple(findings))


def find_repeated_edge_text(texts: list[TextBlock]) -> list[Finding]:
    """查找多页中出现在相近位置的首尾文字。"""
    by_page = defaultdict(list)
    for block in texts:
        if block.source.bbox is not None:
            by_page[block.source.pdf_page].append(block)
    candidates = defaultdict(list)
    for blocks in by_page.values():
        blocks.sort(key=lambda block: block.source.bbox[1])
        for block in (blocks[0], blocks[-1]) if len(blocks) > 1 else blocks:
            key = ("".join(block.text.split()), round(block.source.bbox[1] / 10))
            if key[0]:
                candidates[key].append(block)
    return [Finding("repeated_edge_text", block.source, block.text)
            for group in candidates.values()
            if len({block.source.pdf_page for block in group}) >= 3
            for block in group]


def _inspect_table(table: TableBlock, preceding: tuple) -> list[Finding]:
    """检查表格上下文、疑似空列和年度列的几何对齐。"""
    findings = []
    source = table.sources[0]
    for block in reversed(preceding):
        if not isinstance(block, TextBlock) or block.source.pdf_page != source.pdf_page:
            break
        text = block.text.strip()
        if table.unit is None and re.fullmatch(r"(?:金额)?单位\s*[:：].+", text):
            findings.append(Finding("unlinked_table_unit", block.source, text))
        if table.title is None and re.fullmatch(r".{0,40}(?:资产负债表|利润表|现金流量表)", text):
            findings.append(Finding("unlinked_table_title", block.source, text))

    used_columns = {column for cell in table.cells if cell.text.strip()
                    for column in range(cell.column_index, cell.column_index + cell.column_span)}
    empty_count = table.column_count - len(used_columns)
    if empty_count:
        findings.append(Finding("empty_columns", source, f"{empty_count}/{table.column_count} 列无文字"))

    headers = [cell for cell in table.cells if cell.is_header and
               re.fullmatch(r"[0-9]{4}\s*年(?:度)?", cell.text.strip())]
    visible_years = [cell for cell in table.cells if cell.row_index <= 2 and
                     re.fullmatch(r"[0-9]{4}\s*年(?:度)?", cell.text.strip())]
    if visible_years and (not headers or any(cell.source.bbox is None for cell in visible_years)):
        findings.append(Finding("year_alignment_unchecked", source, "年度列缺少表头标记或单元格坐标"))
        return findings
    for cell in table.cells:
        if cell.is_header or not re.fullmatch(r"[-−－(（]?[0-9][0-9,.]*(?:[)）%])?", cell.text.strip()):
            continue
        same_page = [header for header in headers if header.source.pdf_page == cell.source.pdf_page]
        if not same_page:
            continue
        if cell.source.bbox is None or any(header.source.bbox is None for header in same_page):
            findings.append(Finding("year_alignment_unchecked", cell.source, cell.text))
            continue
        left, _, right, _ = cell.source.bbox
        matches = [header for header in same_page
                   if min(right, header.source.bbox[2]) > max(left, header.source.bbox[0])]
        if len(matches) == 1 and not (
            matches[0].column_index <= cell.column_index < matches[0].column_index + matches[0].column_span
        ):
            findings.append(Finding("year_column_mismatch", cell.source, f"{matches[0].text} / {cell.text}"))
    return findings
