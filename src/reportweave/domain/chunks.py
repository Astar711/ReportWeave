"""保存供检索和原文引用使用的证据块。"""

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


class RowEvidence(BaseModel):
    """经 PDF 原行、列序及表头核对的年度金额，原表块仍独立保留。"""

    parent_chunk_id: NonEmptyText
    label: NonEmptyText
    years: tuple[int, int]
    amounts: tuple[NonEmptyText, NonEmptyText]
    scope: Literal["合并", "母公司"]
    source: SourceLocation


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

    @model_validator(mode="after")
    def validate_content(self) -> Self:
        """检查块类型、表格内容和数据单元格的原页。"""
        if self.row_evidence:
            row = self.row_evidence
            if (not self.table or self.usage != "evidence" or self.sources != (row.source,)
                    or not row.source.bbox or row.years[0] <= row.years[1]
                    or any(c.row_source != row.source for c in self.table.cells if c.text.strip())):
                raise ValueError("行级证据必须绑定唯一的原行坐标和有序年度")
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
