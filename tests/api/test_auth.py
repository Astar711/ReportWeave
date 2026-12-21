from uuid import uuid4

from reportweave.application.identity.user_management import UserManagement


def test_login(web, access_db):
    """真实密码登录、首次改密、退出、重放与 Cookie 属性。"""
    name = uuid4().hex
    temp, changed = "example-password", "another-password"
    UserManagement(access_db).create_user(name, "员工", temp)
    path = "/api/v1/auth"
    with web.client() as c:
        payload = {"username": name, "password": temp}
        assert c.post(path + "/login", json=payload, headers={"Origin": "https://bad"}).status_code == 403
        response = c.post(path + "/login", json=payload)
        assert response.json()["must_change_password"]
        assert all(k in response.headers["set-cookie"] for k in ("HttpOnly", "Secure", "SameSite=strict"))
        assert c.cookies["rw_session"] not in response.text
        assert c.get(path + "/me").status_code == 403
        assert c.post(path + "/change-password", json={"old_password": temp, "password": changed}).status_code == 204
        assert c.get(path + "/me").status_code == 401
        payload["password"] = changed
        assert c.post(path + "/login", json=payload).status_code == 200
        identity = c.get(path + "/me").json()
        assert identity["username"] == name and identity["permissions"] == []
        token = c.cookies["rw_session"]
        assert c.post(path + "/logout").status_code == 204
        c.cookies.set("rw_session", token)
        assert c.get(path + "/me").status_code == 401


def test_login_limits(web):
    """无效请求不回显密码，缺少自定义头或超过限额拒绝。"""
    path = "/api/v1/auth/login"
    with web.client(limit=1) as c:
        body = {"password": "never-print-this"}
        r = c.post(path, json=body)
        assert r.status_code == 422 and body["password"] not in r.text
        body["username"] = "absent"
        assert c.post(path, json=body).status_code == 401
        assert c.post(path, json=body).status_code == 429
        del c.headers["X-Requested-With"]
        assert c.post(path, json=body).status_code == 403
