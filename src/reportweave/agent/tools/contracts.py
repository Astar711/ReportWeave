"""定义年报工具的数据契约。授权范围由服务端注入。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer

from reportweave.domain.chunks import NonEmptyText, RowEvidence
from reportweave.domain.parsed_documents import SourceLocation, TableCell


# 通用契约：两个工具共享字段约束和失败结果。
StockCode = Annotated[str, Field(pattern=r"^[0-9]{6}$")]
ReportYear = Annotated[int, Field(strict=True, ge=1000, le=9999)]


class ToolError(BaseModel):
    """返回错误类别和脱敏说明，具体应对方式由模型在运行时限制内决定。"""

    model_config = ConfigDict(extra="forbid")

    code: Literal["invalid_input", "forbidden", "version_conflict", "timeout", "execution_failed", "repeated_call"]
    message: NonEmptyText


# list_reports：查询当前用户可访问的年报目录。
class ListReportsInput(BaseModel):
    """无需模型提供参数，拒绝额外字段。"""

    model_config = ConfigDict(extra="forbid")


class CompanyReports(BaseModel):
    """一家公司的授权报告年度。名称缺失时仍可按证券代码查询。"""

    model_config = ConfigDict(extra="forbid")

    stock_code: StockCode
    company_name: NonEmptyText | None = None
    report_years: tuple[ReportYear, ...] = Field(min_length=1)


class ListReportsResult(BaseModel):
    """按公司汇总的目录，无可用年报时返回空列表。"""

    model_config = ConfigDict(extra="forbid")

    companies: tuple[CompanyReports, ...]


# search_report_content：在指定公司和年度的年报全文中检索证据。
class SearchReportInput(BaseModel):
    """由模型填写的年报搜索参数。"""

    model_config = ConfigDict(extra="forbid")

    query: NonEmptyText = Field(max_length=512, description="要在年报中查找的关键词或问题")
    stock_code: StockCode = Field(description="六位证券代码，例如 000858")
    report_year: ReportYear = Field(description="年报标题中的报告年度")
    limit: int = Field(default=5, strict=True, ge=1, le=20, description="最多返回的内容块数")


class DeliverySearchInput(SearchReportInput):
    """本批次的交付意图只在运行时使用，不影响检索条件。"""

    delivery_policy: Literal["explore", "if_complete"] = Field(
        default="explore",
        description="默认 explore，先看结果。确认任务覆盖原问且无需进一步判断时，"
                    "可选 if_complete 授权证据齐全且核验通过后直接交付。仅本批全为搜索且全部授权时生效。",
    )


class ReportSearchHit(BaseModel):
    """一个命中的年报内容块及其原文出处。"""

    model_config = ConfigDict(extra="forbid")

    chunk_id: NonEmptyText  # 切分阶段生成的块 ID。
    document_version_id: NonEmptyText  # 内容所属的归档年报版本。
    text: NonEmptyText  # 提供给模型的命中文本。
    section_path: tuple[NonEmptyText, ...] = ()
    table_title: str | None = None
    row_evidence: RowEvidence | None = None
    row_parent: tuple[NonEmptyText, SourceLocation] | None = None
    header_cells: tuple[TableCell, ...] = ()
    unit: str | None = None
    currency: str | None = None
    sources: tuple[SourceLocation, ...] = Field(min_length=1)  # PDF 原页及可用坐标。
    usage: Literal["evidence", "reference_only"]  # 可用于核验，或仅用于定位原文。


class SearchReportResult(BaseModel):
    """成功执行的查询结果，未命中时返回空列表。"""

    model_config = ConfigDict(extra="forbid")

    hits: tuple[ReportSearchHit, ...]
    degraded: tuple[Literal["bm25", "dense", "rerank"], ...] = ()

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if not self.degraded:
            data.pop("degraded", None)
        return data
