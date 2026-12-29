"""保存供检索和原文引用使用的证据块。"""

import re
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator

from reportweave.domain.parsed_documents import SourceLocation, TableCell, TableMetadata


NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class TableChunkContent(BaseModel):
    """表格片段及其上下文，单元格沿用解析结果中的行列索引。"""

    title: str | None = None
    unit: str | None = None
    currency: str | None = None
    title_source: SourceLocation | None = None
    unit_source: SourceLocation | None = None
    header_cells: tuple[TableCell, ...] = ()
    cells: tuple[TableCell, ...] = ()
    footnote_sources: tuple[SourceLocation, ...] = ()
    continuation_of: SourceLocation | None = None
    metadata: TableMetadata | None = None

    @property
    def context_sources(self) -> tuple[SourceLocation, ...]:
        """表题、单位和各层表头独立回链，不作为金额引文的候选页。"""
        locations = [self.title_source, self.unit_source, *(cell.source for cell in self.header_cells)]
        result = []
        for source in locations:
            if source and source.bbox and source not in result:
                result.append(source)
        return tuple(result)


class RowEvidence(BaseModel):
    """经 PDF 原行、列序及表头核对的年度金额，原表块仍独立保留。"""

    parent_chunk_id: NonEmptyText
    label: NonEmptyText
    # 年末与同年年初并列时，年度证据仅收录首列年末数。年初原值留在表格中。
    years: tuple[int, int] | tuple[int]
    amounts: tuple[NonEmptyText, NonEmptyText] | tuple[NonEmptyText]
    scope: Literal["合并", "母公司"]
    source: SourceLocation

    @property
    def metric(self) -> str:
        return self.normalize_label(self.label)

    @staticmethod
    def normalize_label(raw: str) -> str:
        """只剥离报表编号、列举前缀及明确的亏损符号说明，完整标签仍用于引文。"""
        label = re.sub(r"^(?:[一二三四五六七八九十]+、|(?:其中|加|减)[:：])", "", raw).strip()
        label = re.sub(r"^\d+[.．、]\s*(?=[\u4e00-\u9fff])", "", label)
        return re.sub(r"[（(](?:净)?亏损(?:总额)?以[“\"][－−-][”\"]号填列[）)]$", "", label)


class Chunk(BaseModel):
    """统一证据块，ID 由切分器根据文档版本、策略和原文锚点生成。"""

    chunk_id: NonEmptyText
    document_version_id: NonEmptyText
    kind: Literal["text", "table"]
    text: NonEmptyText
    section_path: tuple[NonEmptyText, ...] = ()
    sources: tuple[SourceLocation, ...] = Field(min_length=1)
    # 出处或含义仍待核验的内容可检索到原页，供人工复核。
    usage: Literal["evidence", "reference_only"]
    table: TableChunkContent | None = None
    row_evidence: RowEvidence | None = None
    # 读取已校验文档时从同表原始行重建，不以缓存中的声明为凭。
    row_parent: tuple[NonEmptyText, SourceLocation] | None = None

    @model_validator(mode="after")
    def validate_content(self) -> Self:
        """检查块类型、表格内容和数据单元格的原页。"""
        if self.row_evidence:
            row = self.row_evidence
            if (not self.table or self.usage != "evidence" or self.sources != (row.source,)
                    or not row.source.bbox or len(row.years) != len(row.amounts)
                    or (len(row.years) == 2 and row.years[0] <= row.years[1])
                    or any(c.row_source != row.source for c in self.table.cells if c.text.strip())):
                raise ValueError("行级证据必须绑定唯一的原行坐标和有序年度")
            if self.table.continuation_of:
                page = row.source.pdf_page - 1
                context = (self.table.title_source, self.table.unit_source,
                           *(c.source for c in self.table.header_cells))
                if (self.table.continuation_of.pdf_page != page or not self.table.header_cells
                        or any(not s or not s.bbox or s.pdf_page != page for s in context)):
                    raise ValueError("续表行必须带前页标题、单位和各层表头坐标")
        if self.kind == "text":
            if self.table is not None:
                raise ValueError("正文证据块不能包含表格内容")
            return self
        if self.table is None:
            raise ValueError("表格证据块须包含表格内容")
        if self.usage == "evidence" and not self.table.cells:
            raise ValueError("用于引用的表格须包含数据单元格")
        pages = {source.pdf_page for source in self.sources}
        if any(cell.source.pdf_page not in pages for cell in self.table.cells):
            raise ValueError("数据单元格的页码须包含在证据块来源中")
        return self
