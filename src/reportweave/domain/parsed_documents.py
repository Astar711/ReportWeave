"""保存年报解析后的结构和原文位置。"""

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, FiniteFloat, field_validator, model_validator


BoundingBox = tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat]


class SourceLocation(BaseModel):
    """PDF 物理页序从 1 开始，坐标以页面左上角为原点、单位为点。"""

    pdf_page: int = Field(ge=1)
    bbox: BoundingBox | None = None
    printed_page_label: str | None = None

    @field_validator("bbox")
    @classmethod
    def validate_bbox(cls, bbox: BoundingBox | None) -> BoundingBox | None:
        """检查左上角与右下角的坐标顺序。"""

        if bbox is not None:
            x0, y0, x1, y1 = bbox
            if x0 > x1 or y0 > y1:
                raise ValueError("边界框须按左上角、右下角的顺序给出")
        return bbox


class TextBlock(BaseModel):
    """标题、段落或附注及其原文位置。"""

    kind: Literal["heading", "paragraph", "footnote"]
    text: str = Field(min_length=1)
    source: SourceLocation


class TableCell(BaseModel):
    """表格单元格，行列索引从 0 开始，原值按文本保存。"""

    row_index: int = Field(ge=0)
    column_index: int = Field(ge=0)
    row_span: int = Field(default=1, ge=1)
    column_span: int = Field(default=1, ge=1)
    text: str
    source: SourceLocation
    is_header: bool = False
    raw_text: str | None = None
    row_source: SourceLocation | None = None


class TableMeasure(BaseModel):
    """整表的默认计量口径，原始标签用于回查。"""

    unit: Literal["元", "股", "百分比", "百分点"] | None = None
    multiplier: int | None = Field(default=None, ge=1)
    currency: Literal["CNY", "USD", "HKD"] | None = None
    raw_unit: str | None = None
    raw_currency: str | None = None
    source: SourceLocation | None = None


class TableColumn(BaseModel):
    """列的业务角色和期间，财年来自列标题。"""

    column_index: int = Field(ge=0)
    role: Literal["item", "note", "period", "unknown"] = "unknown"
    period_kind: Literal["instant", "duration"] | None = None
    fiscal_year: int | None = Field(default=None, ge=1900, le=2099)
    as_of: date | None = None
    status: Literal["recognized", "unresolved", "conflict"] = "unresolved"
    raw_labels: tuple[str, ...] = ()
    sources: tuple[SourceLocation, ...] = ()


class TableMetadata(BaseModel):
    """解析与切分共用的财务表格元数据。"""

    statement_type: Literal["balance_sheet", "income_statement", "cash_flow", "equity_changes"] | None = None
    scope: Literal["consolidated", "parent_company"] | None = None
    raw_title: str | None = None
    title_source: SourceLocation | None = None
    period_label: str | None = None
    period_source: SourceLocation | None = None
    measure: TableMeasure = Field(default_factory=TableMeasure)
    columns: tuple[TableColumn, ...] = ()


class TableBlock(BaseModel):
    """结构化表格，可保留跨页来源和合并单元格。"""

    kind: Literal["table"] = "table"
    title: str | None = None
    unit: str | None = None
    currency: str | None = None
    title_source: SourceLocation | None = None
    unit_source: SourceLocation | None = None
    period_label: str | None = None
    period_source: SourceLocation | None = None
    continuation_of: SourceLocation | None = None
    metadata: TableMetadata | None = None
    row_count: int = Field(ge=1)
    column_count: int = Field(ge=1)
    sources: tuple[SourceLocation, ...] = Field(min_length=1)
    cells: tuple[TableCell, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_cells(self) -> Self:
        """校验单元格的行列范围、占用位置和来源页。"""

        source_pages = {location.pdf_page for location in self.sources}
        occupied: set[tuple[int, int]] = set()
        for cell in self.cells:
            if cell.source.pdf_page not in source_pages:
                raise ValueError("单元格来源页必须包含在表格来源页中")
            if cell.row_source and cell.row_source.pdf_page != cell.source.pdf_page:
                raise ValueError("已核验行与单元格的来源页必须一致")

            row_end = cell.row_index + cell.row_span
            column_end = cell.column_index + cell.column_span
            if row_end > self.row_count or column_end > self.column_count:
                raise ValueError("单元格超出表格的行列范围")

            for row in range(cell.row_index, row_end):
                for column in range(cell.column_index, column_end):
                    position = (row, column)
                    if position in occupied:
                        raise ValueError(f"表格单元格重叠：行 {row}，列 {column}")
                    occupied.add(position)
        return self


ParsedBlock = Annotated[TextBlock | TableBlock, Field(discriminator="kind")]


class ParsedDocument(BaseModel):
    """按阅读顺序保存指定年报版本的解析块。"""

    document_version_id: str = Field(min_length=1)
    blocks: tuple[ParsedBlock, ...]
    parser_settings: dict[str, str | int | bool] | None = None
    source_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
