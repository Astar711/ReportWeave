from hashlib import sha256

import pymupdf


def test_pages(web, enterprise, tmp_path):
    """真实渲染页面，撤权后不可重放，禁止缓存。"""
    e = enterprise
    doc = e.versions["a"]
    doc.archive_path = tmp_path / "raw.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(doc.archive_path)
    doc.sha256 = sha256(doc.archive_path.read_bytes()).hexdigest()
    with web.client(e.token) as c:
        base = "/api/v1/reports"
        assert len(c.get(base).json()) == 1
        assert c.get(base + "/a").json() == {"report_year": 2024, "document_version_id": "a", "stock_code": "000858"}
        assert c.get(base + "/b").status_code == 404
        response = c.get(base + "/a/pages/1")
        assert response.content.startswith(b"\x89PNG")
        assert response.headers["cache-control"] == "no-store"
        e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
        assert c.get(base + "/a/pages/1").status_code == 404
