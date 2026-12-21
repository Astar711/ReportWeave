def test_health(web):
    """运行中依赖失效不泄露底层异常，关闭释放资源。"""
    with web.client() as c:
        assert c.get("/health/live").status_code == c.get("/health/ready").status_code == 200
        assert "/api/v1/conversations" in c.get("/openapi.json").json()["paths"]
        web.probe.side_effect = RuntimeError("secret-path")
        response = c.get("/health/ready")
        assert response.status_code == 503 and "secret-path" not in response.text
    assert web.closed == 1
