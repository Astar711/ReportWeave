"""流式协议、授权重放和真实网络断开。"""

import json
import socket
from threading import Event, Thread
from time import monotonic, sleep

import httpx
import uvicorn
from langchain_core.messages import AIMessage

BASE = "/api/v1/conversations"


def test_stream_replay(web, enterprise):
    """流式与普通接口复用幂等结果，提交失败不能交付原文。"""
    with web.client(enterprise.token) as c:
        url = f"{BASE}/{c.post(BASE).json()['id']}/messages"
        args = dict(json={"question": "问题"}, headers={"Idempotency-Key": "request-1"})
        r = c.post(url + "/stream", **args)
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.text.startswith("event: queued") and r.text.count("event: final") == 1
        data = json.loads(r.text.split("event: final\ndata: ")[1])
        assert c.post(url, **args).json() == data
        assert c.post(url, json={"question": "换题"}, headers=args["headers"]).status_code == 409
        assert web.invoke.call_count == len(c.get(url).json()) == 1
        web.deliver.return_value = False
        failed = c.post(url + "/stream", json={"question": "被拒绝"})
        assert "event: error" in failed.text and "回答" not in failed.text
        assert "event: final" not in failed.text and len(c.get(url).json()) == 1
        assert c.get("/openapi.json").status_code == 200


def test_replay_revoked(web, enterprise):
    """历史重放和新问题执行均不得绕过资料授权。"""
    e = enterprise
    web.invoke.side_effect = [AIMessage(content="", tool_calls=[dict(id="t", name="search_report_content",
                              args=dict(stock_code="000858", report_year=2024, query="营业收入"))]),
                              AIMessage(content="受限答案")]
    with web.client(e.token) as c:
        url = f"{BASE}/{c.post(BASE).json()['id']}/messages"
        args = dict(json={"question": "问题"}, headers={"Idempotency-Key": "same"})
        assert c.post(url, **args).status_code == 200
        e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
        assert c.post(url, **args).status_code == 403
        assert "受限答案" not in c.post(url + "/stream", **args).text


def test_disconnect(web, enterprise):
    """真实 TCP 连接收到进度后关闭，阻塞线程退出前仍保留名额。"""
    started, release = Event(), Event()

    def slow(*args, **kwargs):
        """在测试线程允许之前保持模型调用阻塞。"""
        started.set()
        assert release.wait(10)
        return AIMessage(content="迟到答案")

    web.invoke.side_effect = slow
    app = web.client(enterprise.token, capacity=1).app
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            end = monotonic() + 10
            while not server.started and monotonic() < end:
                sleep(0.02)
            assert server.started
            with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", trust_env=False,
                              headers={"Origin": "https://testserver", "X-Requested-With": "ReportWeave"},
                              cookies={"rw_session": enterprise.token}) as client:
                url = f"{BASE}/{client.post(BASE).json()['id']}/messages"
                with client.stream("POST", url + "/stream", json={"question": "断开"}) as response:
                    # 持有迭代器直到显式断开，避免提前析构关闭底层 HTTP 连接。
                    lines = response.iter_lines()
                    assert next(line for line in lines if line == "event: progress")
                    assert started.wait(3)
                    scheduler = app.state.services.scheduler
                    job, = scheduler.pending
                assert job.control.token.wait(3)
                assert job in scheduler.pending
                release.set()
                end = monotonic() + 5
                while scheduler.pending and monotonic() < end:
                    sleep(0.02)
                assert not scheduler.pending and client.get(url).json() == []
        finally:
            release.set()
            server.should_exit = True
            thread.join(10)
