"""工作台配置发布不能扩大资料可见范围。"""
from uuid import uuid4

from reportweave.domain.access import Role
from reportweave.infrastructure.database.repositories.pipelines import for_turn


def test_snapshot_publish_and_rollback(web,enterprise,access_db):
    e = enterprise
    url = f"/api/v1/rag/{e.library}"
    with web.client(e.token) as c:
        assert c.get("/api/v1/rag/components").status_code == 403
        assert c.post(url+"/profiles",json={"name":"denied"}).status_code==403
    with web.client(e.operator) as c:
        assert c.get("/api/v1/rag/components").json()["retrieval"]["mode"]["default"]=="hybrid"
        assert c.get(url).json()["documents"]==[]
        assert c.post(url+"/debug",json={"document":"a","query":"营收","retrieval":{}}).status_code==403
        assert c.post(url+"/profiles",json={"name":"invalid","retrieval":{"reranker_directory":"x"}}).status_code==422
        assert c.post(url+"/profiles",json={"name":"invalid","slicing":{"overlap":500}}).status_code==422

        def save(mode):
            body={"name":mode,"retrieval":{"mode":mode}}
            return c.post(url+"/profiles",json=body).json()["id"]

        def release(profile,expected=None):
            return c.post(url+"/releases",json={"profile":profile,"expected_release":expected})

        def current():
            with access_db.sessions() as session:
                return for_turn(session,e.user,"idx")

        first = save("bm25")
        assert first == save("bm25")
        second = save("dense")
        assert not current()
        one = release(first).json()["id"]
        assert current()["a"].mode=="bm25"
        assert release(second).status_code==422
        two = release(second,one).json()["id"]
        assert current()["a"].mode=="dense"
        assert release(first,two).status_code==200
        assert current()["a"].mode=="bm25"
        assert len(c.get(url).json()["releases"])==3
        other = e.kb.create(e.operator,uuid4().hex).id
        e.kb.add_document(e.operator,other,"a")
        assert c.post(f"/api/v1/rag/{other}/releases",json={
            "profile":second,"expected_release":None}).status_code==404
        other_url = f"/api/v1/rag/{other}"
        new_id = c.post(other_url+"/profiles",json={"name":"other","retrieval":{"mode":"dense"}}).json()["id"]
        assert c.post(other_url+"/releases",json={"profile":new_id,"expected_release":None}).status_code==200
        assert current()["a"].mode=="bm25"
        e.access.grants.set_grant(e.admin,e.user,other,enabled=True)
        assert current()["a"].mode=="dense"
        e.access.grants.set_grant(e.admin,e.user,other,enabled=False)
        assert current()["a"].mode=="bm25"
        e.access.grants.set_grant(e.admin,e.user,e.library,enabled=False)
        assert current()=={}


def test_debug_requires_library_and_document_grant(web,enterprise):
    e = enterprise
    e.access.roles.set_role(e.admin,e.user,Role.KNOWLEDGE_ADMIN,enabled=True)
    url = f"/api/v1/rag/{e.library}"
    with web.client(e.token) as c:
        assert c.get(url).json()["documents"][0]["document_version_id"]=="a"
        c.app.state.services.rag.debug_search = lambda **kwargs: None
        data = {"document":"a","query":"营收","retrieval":{}}
        assert c.post(url+"/debug",json=data).status_code==200
        assert c.post(url+"/debug",json={**data,"document":"b"}).status_code==403
        def revoke(**kwargs):
            e.access.grants.set_grant(e.admin,e.user,e.library,enabled=False)
        c.app.state.services.rag.debug_search = revoke
        assert c.post(url+"/debug",json=data).status_code==403


def test_chat_uses_release(web, enterprise):
    from langchain_core.messages import AIMessage

    e = enterprise
    url = f"/api/v1/rag/{e.library}"
    with web.client(e.operator) as c:
        profile = c.post(url + "/profiles", json={
            "name": "fast", "retrieval": {"mode": "bm25"}}).json()["id"]
        assert c.post(url + "/releases", json={"profile": profile, "expected_release": None}).status_code == 200
    web.invoke.side_effect = [
        AIMessage(content="", tool_calls=[dict(id="call", name="search_report_content",
            args=dict(stock_code="000858", report_year=2024, query="营收"))]),
        AIMessage(content="没有找到证据"),
    ]
    with web.client(e.token) as c:
        base = "/api/v1/conversations"
        key = c.post(base).json()["id"]
        c.post(f"{base}/{key}/messages", json={"question": "分析年度经营变化"})
        assert web.search.call_args.kwargs["profile"].mode == "bm25"


def test_upload_trial(web, enterprise):
    from threading import Lock
    import json
    import pymupdf
    from reportweave.application.rag.experiment import run_trial

    e = enterprise
    url = f"/api/v1/rag/{e.library}/experiments"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((80, 200), "Revenue increased")
        pdf.new_page().insert_text((80, 200), "Net profit")
        data = pdf.tobytes()
    plan = dict(identity=dict(stock_code="000858", report_year=2024, report_type="annual_report_full"),
                slicing=dict(detect_tables=False, clean=False))
    with web.client(e.token) as c:
        def upload(content=data):
            return c.post(url, files={"pdf": ("trial.pdf", content, "application/pdf")},
                          data={"plan": json.dumps(plan)})
        assert upload().status_code == 403
        e.access.roles.set_role(e.admin, e.user, Role.KNOWLEDGE_ADMIN, enabled=True)
        rag = c.app.state.services.rag
        rag.trial = lambda data, plan, auth: run_trial(data, plan, None, Lock(), auth)
        assert upload(b"fake").status_code == 422
        with rag.trial_lock:
            assert upload().status_code == 429
        response = upload()
        assert response.status_code == 200
        assert response.json()["pages"] == 2 and "Net profit" in response.text
        plan["queries"] = ["x"] * 11
        assert upload().status_code == 422
        plan["queries"] = []
        def revoke(*args):
            e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
            return {"secret": "must not return"}
        rag.trial = revoke
        assert upload().status_code == 403


def test_benchmark_access_and_version(web, enterprise, monkeypatch):
    from types import SimpleNamespace as NS
    from reportweave.application.rag import benchmark
    from reportweave.evaluation.dataset import load
    from pathlib import Path
    e = enterprise
    url = f"/api/v1/rag/{e.library}/benchmark"
    with web.client(e.token) as c:
        assert c.get(url).status_code == 403
        e.access.roles.set_role(e.admin, e.user, Role.KNOWLEDGE_ADMIN, enabled=True)
        e.versions["a"].sha256 = "0" * 64
        assert c.get(url).json()["cases"] == []
        e.versions["a"].sha256 = load(Path("evaluation_data_v2"))[0]["pdf"]["000858_2024"]
        bank = c.get(url).json()
        case = bank["cases"][0]["id"]
        body = dict(dataset=bank["dataset"], index_version="idx", cases=[case], k=5,
                    strategies={"A": {"mode":"bm25"}, "B": {"mode":"dense"}})
        assert c.post(url, json={**body, "k": 6}).status_code == 422
        assert c.post(url, json={**body, "cases":[case,case]}).status_code == 422
        assert c.post(url, json={**body, "index_version":"old"}).status_code == 422
        monkeypatch.setattr(benchmark, "ChunkReader", lambda *a: NS(index_version_id="idx",
                            read=lambda doc: NS(chunks=[])))
        rag = c.app.state.services.rag
        rag.debug_search = lambda **kwargs: ()
        result = c.post(url, json=body).json()
        assert len(result["results"]) == 2
        assert result["results"][0]["summary"]["stages"]["context"]["recall"] == 0
        def revoke(**kwargs):
            e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
        rag.debug_search = revoke
        assert c.post(url, json=body).status_code == 403
