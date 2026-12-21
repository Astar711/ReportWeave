from uuid import uuid4


def test_admin(web, enterprise):
    """员工无法管理；管理员分配和撤销角色、资料，禁用后令牌失效。"""
    e = enterprise
    url = "/api/v1/admin/users"
    with web.client(e.admin) as admin, web.client(e.token) as employee, web.client(e.operator) as operator:
        assert employee.get(url).status_code == 403
        assert "password_hash" not in admin.get(url).text
        data = dict(username=uuid4().hex, display_name="员工", password="temporary-password")
        r = admin.post(url, json=data)
        assert r.status_code == 201 and "password" not in r.json()
        assert admin.post(url, json=data).status_code == 409
        user = url + "/" + r.json()["id"]
        assert admin.put(user + "/roles/employee").status_code == 204
        assert admin.get(user + "/access").json()["roles"] == ["employee"]
        assert admin.delete(user + "/roles/employee").status_code == 204
        libs = "/api/v1/knowledge-bases"
        key = operator.post(libs, json={"name": uuid4().hex}).json()["id"]
        assert operator.put(f"{libs}/{key}/documents/b").status_code == 204
        assert operator.put(f"{libs}/{key}/documents/b").status_code == 204
        path = f"{url}/{e.user}/grants/{key}"
        assert admin.put(path).status_code == 204
        assert len(employee.get(libs).json()) == 2
        assert admin.delete(path).status_code == 204
        assert len(employee.get(libs).json()) == 1
        assert admin.patch(f"{url}/{e.user}/status", json={"status": "disabled"}).status_code == 204
        assert employee.get("/api/v1/auth/me").status_code == 401
