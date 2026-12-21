from hashlib import sha256

import pymupdf
import pytest

from reportweave.application.knowledge.report_reader import ReportReader
from reportweave.domain.access import AccessDenied


def test_original_page(enterprise, tmp_path):
    """实际渲染一页 PDF，拒绝跨范围、越界、篡改和旧引用重放。"""
    e = enterprise
    doc = e.versions["a"]
    doc.archive_path = tmp_path / "sample.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(doc.archive_path)
    doc.sha256 = sha256(doc.archive_path.read_bytes()).hexdigest()
    reports = ReportReader(e.access, e.docs, lambda: e.manifest)
    assert reports.get_report_page(e.token, "a", 1).startswith(b"\x89PNG")
    for page in (0, 2):
        with pytest.raises(ValueError):
            reports.get_report_page(e.token, "a", page)
    with pytest.raises(AccessDenied):
        reports.get_report_page(e.token, "b", 1)
    doc.archive_path.write_bytes(b"changed")
    with pytest.raises(AccessDenied, match="归档校验"):
        reports.get_report_page(e.token, "a", 1)
    e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
    with pytest.raises(AccessDenied, match="当前范围"):
        reports.get_report_page(e.token, "a", 1)


def test_session_and_user_boundary(enterprise, employee_factory, access_db):
    """别人的引用不授予读取权，退出后旧链接失效。"""
    from reportweave.application.identity.authentication import Authentication
    from reportweave.domain.auth import AuthenticationError
    from reportweave.domain.access import Role

    e = enterprise
    reports = ReportReader(e.access, e.docs, lambda: e.manifest)
    other, token = employee_factory()
    e.access.roles.set_role(e.admin, other, Role.EMPLOYEE, enabled=True)
    with pytest.raises(AccessDenied):
        reports.get_report_page(token, "a", 1)
    Authentication(access_db).logout(e.token)
    with pytest.raises(AuthenticationError):
        reports.get_report_page(e.token, "a", 1)
