"""管理视图与阅读范围分别鉴权。"""

from uuid import uuid4


def test_binding_visibility_and_last_path(web, enterprise):
    """同一版本的最后一条读取路径撤销后才失权。"""
    e = enterprise
    base = "/api/v1/knowledge-bases"
    with web.client(e.admin) as admin, web.client(e.operator) as owner, web.client(e.token) as user:
        key = owner.post(base, json={"name": uuid4().hex, "description": "管理说明"}).json()["id"]
        links = f"{base}/{key}/documents"
        assert user.get(base + "/catalog").status_code == user.get(links).status_code == 403
        assert all(set(row) == {"id", "name"} for row in admin.get(base + "/management").json())
        for version in ("b", "a"):
            assert owner.put(f"{links}/{version}").status_code == 204
        assert owner.get(links + "?limit=1&offset=1").json() == ["b"]
        assert owner.get("/api/v1/reports/a").status_code in (403, 404)
        grants = f"/api/v1/admin/users/{e.user}/grants/"
        assert admin.put(grants + key).status_code == 204
        assert admin.delete(grants + str(e.library)).status_code == 204
        assert user.get("/api/v1/reports/a").status_code == 200
        assert owner.delete(links + "/a").status_code == 204
        assert user.get("/api/v1/reports/a").status_code == 404
        assert user.get("/api/v1/reports/b").status_code == 200
        assert owner.post(f"{base}/{key}/archive").status_code == 204
        assert user.get("/api/v1/reports/b").status_code == 404
        assert owner.get(links).json() == ["b"]
        rows = owner.get(base + "/catalog?limit=100").json()
        assert any(r["id"] == key and r["status"] == "archived" for r in rows)
