"""问答引用和人工复查共用的受控原页入口。"""

from collections.abc import Callable
from hashlib import sha256

import pymupdf

from reportweave.domain.access import AccessDenied, Permission
from reportweave.domain.indexes import IndexManifest
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.application.authorization.access_policy import AccessPolicy
from reportweave.domain.report_scope import ScopedReport
from reportweave.application.knowledge.report_scope import build_report_scope


class ReportReader:
    """使用服务端归档路径，仅交付获准的一页图像。"""

    def __init__(self, access: AccessPolicy, documents: DocumentStore, manifest: Callable[[], IndexManifest]):
        """清单由当前检索服务提供。"""
        self.access = access
        self.documents = documents
        self.manifest = manifest

    def list_reports(self, token: str) -> tuple[ScopedReport, ...]:
        """重新计算有效授权，不复用旧引用的访问结论。"""
        context, manifest = self.access.resolve_access(token, self.manifest(), Permission.READ)
        return build_report_scope(context, manifest, self.documents).reports

    def get_report_detail(self, token: str, version_id: str) -> ScopedReport:
        """只返回目录字段，未登记和未授权采用相同拒绝信息。"""
        for report in self.list_reports(token):
            if report.document_version_id == version_id:
                return report
        raise AccessDenied("当前范围内没有可查询的对应年报")

    def get_report_page(self, token: str, version_id: str, page: int) -> bytes:
        """页码从 1 开始，校验与渲染使用相同字节，避免校验后文件被替换。"""
        self.get_report_detail(token, version_id)
        doc = self.documents.get_version(version_id)
        if not doc or doc.version_id != version_id:
            raise AccessDenied("归档不可用")
        data = doc.archive_path.read_bytes()
        if sha256(data).hexdigest() != doc.sha256:
            raise AccessDenied("归档校验失败")
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if type(page) is not int or not 1 <= page <= len(pdf):
                raise ValueError("原页页码无效")
            image = pdf[page - 1].get_pixmap(dpi=144).tobytes("png")
        self.get_report_detail(token, version_id)  # 渲染期间也可能发生撤权。
        return image
