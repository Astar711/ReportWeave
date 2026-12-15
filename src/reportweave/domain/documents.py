"""年报接入使用的领域模型。"""

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ReportType(StrEnum):
    ANNUAL_REPORT_FULL = "annual_report_full"
    ANNUAL_REPORT_SUMMARY = "annual_report_summary"


class ReportIdentity(BaseModel):
    """标识公司在哪个报告年度披露了哪类报告。"""

    model_config = ConfigDict(frozen=True)

    # 证券代码用字符串保留前导零，例如 000858。
    stock_code: str = Field(pattern=r"^[0-9]{6}$")
    report_year: int = Field(ge=1000, le=9999)
    report_type: ReportType


class IdentificationEvidence(BaseModel):
    """支持报告身份判断的原文片段，PDF 页序从 1 开始。"""

    pdf_page: int = Field(ge=1)
    excerpt: str = Field(min_length=1)


class DocumentVersion(BaseModel):
    """保存已登记的 PDF 版本及其原件位置。"""

    version_id: str = Field(min_length=1)
    identity: ReportIdentity
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_path: Path
    archive_path: Path
    identification_evidence: tuple[IdentificationEvidence, ...] = Field(min_length=1)


class PendingIdentification(BaseModel):
    """记录身份信息缺失或冲突、需要人工核实的 PDF。"""

    source_path: Path
    reason: str = Field(min_length=1)
    observed_fields: dict[str, str | int] = Field(default_factory=dict)
