"""故障注入只替换 HTTP 连接，不访问远程服务。"""
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Event
from time import monotonic
from unittest.mock import Mock

import pytest
from sqlalchemy import exc as sql_errors

from reportweave.agent.runtime.guards import CallControl, CancellationToken, GuardPolicy, RunStopped, current_control
from reportweave.agent.runtime.spend import request_meter, current
from reportweave.infrastructure.deepseek import DeepSeekChat, DeepSeekError, retry_after
from reportweave.infrastructure.search_postgres import PooledSearch
from reportweave.reliability import Circuit, CircuitOpen, Fault, classify


@pytest.fixture
def wire(monkeypatch):
    connection = Mock()
    monkeypatch.setattr("reportweave.infrastructure.deepseek.HTTPSConnection", connection)
    return connection


def response(status=200, usage=True, delay="0"):
    reply = Mock(status=status)
    reply.getheader.return_value = delay
    body = dict(choices=[dict(message=dict(content="ok"),finish_reason="stop")])
    if usage is True:
        usage = dict(prompt_tokens=40,completion_tokens=10)
    if usage is not None:
        body["usage"] = usage
    reply.read.return_value = json.dumps(body)
    return reply


@contextmanager
def turn(**limits):
    with request_meter(GuardPolicy(backoff_seconds=0, **limits)):
        yield current.get()


def client(**kw):
    return DeepSeekChat(api_key="offline",max_tokens=64,**kw)


def test_single_half_open_probe_and_stale_completions():
    clock = [0.]
    cb = Circuit(1, 5, lambda: clock[0])
    started, release = Event(), Event()

    def slow_success():
        with cb.permit():
            started.set()
            assert release.wait(3)

    with ThreadPoolExecutor(1) as pool:
        old = pool.submit(slow_success)
        assert started.wait(2)
        with pytest.raises(TimeoutError), cb.permit():
            raise TimeoutError
        release.set()
        old.result()
        with pytest.raises(CircuitOpen), cb.permit():
            pytest.fail("开路时不应调用")
        clock[0] = 5
        with cb.permit():
            competing = pool.submit(slow_success)
            with pytest.raises(CircuitOpen):
                competing.result()
        with cb.permit():
            pass


def test_half_open_failure_restarts_cooldown():
    now = [0.]
    gate = Circuit(1,5,lambda: now[0])
    for point in [0,5]:
        now[0] = point
        with pytest.raises(TimeoutError), gate.permit():
            raise TimeoutError
        with pytest.raises(CircuitOpen), gate.permit():
            pass
    now[0] = 10
    with gate.permit():
        pass


def test_business_denial_cancel_and_empty_do_not_trip():
    gate = Circuit(1)
    for exc in (ValueError, PermissionError, RunStopped("cancelled","cancel")):
        with pytest.raises(Exception),gate.permit():
            raise exc
    with pytest.raises(TimeoutError),gate.permit(cancelled=lambda: True):
        raise TimeoutError
    with gate.permit():
        pass


@pytest.mark.parametrize("status", [401,403,422,500,503])
def test_no_blind_replay(wire,status):
    wire.return_value.getresponse.return_value = response(status)
    model = client()
    with turn() as meter, pytest.raises(DeepSeekError):
        model._request([], "agent")
    assert wire.call_count == 1
    assert meter.requests[0]["settlement"] == ("rejected" if status<500 else "unknown")
    assert bool(meter.unknown_tokens) == (status>=500)


@pytest.mark.parametrize("failure", ["connect", "throttle"])
def test_retries_are_physical_calls(wire, failure):
    conn = wire.return_value
    if failure=="connect":
        conn.connect.side_effect = [ConnectionRefusedError(), None]
        conn.getresponse.return_value = response()
    else:
        conn.getresponse.side_effect = [response(429),response()]
    model = client()
    with turn() as meter:
        assert model._request([], "extract")["content"] == "ok"
    assert len(model.calls)==len(meter.requests)==2
    assert meter.tokens==50 and meter.unknown_tokens==0
    assert meter.requests[0]["settlement"] in {"not_sent","rejected"}
    assert meter.requests[1]["settlement"]=="measured"


def test_retry_after_beyond_deadline_rejected(wire):
    conn = wire.return_value
    conn.getresponse.return_value = response(429, delay="90")
    with turn(),pytest.raises(DeepSeekError):
        client(timeout=1)._request([], "agent")
    assert conn.request.call_count==1
    at = datetime(2027,1,1,tzinfo=UTC)
    assert retry_after("Fri, 01 Jan 2027 00:00:04 GMT",at)==4
    assert retry_after("untrusted",at)==float("inf")


def test_cancel_during_backoff(wire):
    token = CancellationToken()
    token.wait = lambda delay: token.cancel()
    ctx = current_control.set(CallControl(monotonic()+30,token))
    wire.return_value.getresponse.return_value = response(429,delay="1")
    try:
        with turn(),pytest.raises(TimeoutError):
            client()._request([], "agent")
        assert wire.call_count==1
    finally:
        current_control.reset(ctx)


@pytest.mark.parametrize("error",[ConnectionResetError(),TimeoutError()])
def test_unknown_spend_can_exhaust_next_request(wire,error):
    wire.return_value.getresponse.side_effect = error
    model = client()
    with turn(max_total_tokens=120) as meter:
        with pytest.raises((DeepSeekError,TimeoutError)):
            model._request([], "agent")
        assert meter.unknown_tokens==meter.tokens>=64
        assert meter.unknown_usd==meter.usd>0
        with pytest.raises(RunStopped,match="预算"):
            model._request([], "agent")
    assert wire.call_count==1


@pytest.mark.parametrize("usage",[None, {},{"prompt_tokens":True,"completion_tokens":1}])
def test_unreported_usage_keeps_hold_without_double_charge(wire,usage):
    wire.return_value.getresponse.return_value = response(usage=usage)
    with turn() as meter:
        client()._request([], "agent")
        meter.settle("unknown")
        assert meter.tokens==meter.unknown_tokens==meter.requests[0]["estimated"]+64
        assert meter.usd==meter.unknown_usd>0


def test_review_reservation_protects_calls_and_tokens(wire):
    wire.return_value.getresponse.return_value = response()
    with turn() as meter:
        meter.reserve_judge=True
        model=client(max_calls=1)
        with pytest.raises(RunStopped):
            model._request([], "compose")
        assert wire.call_count==0
        model._request([], "judge")
    with turn(max_total_tokens=4000) as meter:
        meter.reserve_judge=True
        with pytest.raises(RunStopped):
            client()._request([], "agent")
        assert meter.requests==[]


def test_provider_health_shared_only_by_sibling_turns(wire):
    wire.return_value.getresponse.return_value=response(503)
    origin=client()
    with turn():
        for _ in range(3):
            with pytest.raises(DeepSeekError):
                origin.model_copy(update={"calls":[]})._request([], "agent")
        with pytest.raises(DeepSeekError) as rejected:
            origin.model_copy(update={"calls":[]})._request([], "extract")
        assert rejected.value.fault==Fault.OPEN and wire.call_count==3
        wire.return_value.getresponse.return_value=response()
        assert client()._request([], "agent")["content"]=="ok"


def test_query_uses_local_statement_timeout_and_returns_slot():
    from threading import BoundedSemaphore
    slots=BoundedSemaphore(1)
    engine=Mock()
    conn=engine.connect.return_value.__enter__=Mock()
    engine.connect.return_value.__exit__=Mock(return_value=False)
    driver=conn.return_value.connection.driver_connection
    backend=PooledSearch(engine,Mock(return_value=Mock(search=Mock(side_effect=RuntimeError))),slots)
    token=CancellationToken()
    ctx=current_control.set(CallControl(monotonic()+2,token))
    try:
        with pytest.raises(RuntimeError):
            backend.search("local")
        sql,args=driver.execute.call_args.args
        assert "statement_timeout" in sql and "true" in sql and 0<int(args[0])<=2000
        assert slots.acquire(blocking=False)
        token.cancel()
        with pytest.raises(RunStopped):
            backend.search("local")
        assert engine.connect.call_count==1
    finally:
        current_control.reset(ctx)
    assert classify(sql_errors.TimeoutError())==Fault.TIMEOUT


@contextmanager
def checkpoint(data=None, save=None):
    from reportweave.agent.runtime.checkpoint import Journal, active, initial
    journal = Journal(data or initial("idx", ["a"], "cfg"), save or (lambda *_: None), None)
    token = active.set(journal)
    try:
        yield journal
    finally:
        active.reset(token)


@pytest.mark.parametrize("limit", ["requests", "tokens", "usd"])
def test_replay_charges_retry_once_and_never_refills(wire, limit):
    """一次 429 加一次成功，恢复后仍然占两次物理尝试。"""
    conn = wire.return_value
    conn.getresponse.side_effect = [response(429),response()]
    with checkpoint() as first, turn() as meter:
        client()._request([], "extract")
        assert len(meter.requests)==2 and meter.tokens==50
        usd = meter.usd
    saved = json.loads(json.dumps(first.data))
    config = dict(requests={}, tokens=dict(max_total_tokens=100), usd=dict(max_cost_usd=usd))[limit]
    model = client(max_calls=2 if limit=="requests" else 8)
    with checkpoint(saved) as replay, turn(**config) as meter:
        assert model._request([], "extract") == {"content":"ok"}
        assert meter.tokens == 50 and meter.usd == usd and len(meter.requests)==2
        assert replay.reused == 1 and len(model.calls)==2
        assert [i["settlement"] for i in meter.requests] == ["rejected","measured"]
        with pytest.raises(RunStopped) as stopped:
            model._request([], "agent")
        assert stopped.value.status=="budget_exhausted"
    assert wire.call_count==2


def test_uncertain_reservation_precedes_network(wire):
    from reportweave.agent.runtime.checkpoint import CheckpointError

    class Crash(BaseException):
        pass

    snapshots = []
    def save(data, spend):
        snapshots.append(json.loads(json.dumps((data,spend))))

    conn = wire.return_value
    conn.getresponse.side_effect = Crash()
    with checkpoint(save=save), turn(), pytest.raises(Crash):
        client()._request([{"role":"user","content":"private prompt"}], "agent")
    data, spend = snapshots[-1]
    assert "private prompt" not in str(data)
    assert spend["tokens"] == spend["unknown_tokens"] > 0
    assert spend["usd"] == spend["unknown_usd"] > 0
    with checkpoint(data), turn(), pytest.raises(CheckpointError) as exc:
        client()._request([{"role":"user","content":"private prompt"}], "agent")
    assert exc.value.code=="uncertain_call" and wire.call_count==1


def test_lost_lease_never_sends(wire):
    save = Mock(side_effect=TimeoutError)
    with checkpoint(save=save) as journal, turn(), pytest.raises(TimeoutError):
        client()._request([], "agent")
    assert not wire.called
    with pytest.raises(TimeoutError):
        journal.ready()


def test_readonly_attempt_replayed_with_remaining_retries():
    from reportweave.agent.runtime.guards import RunGuards
    from reportweave.agent.runtime.checkpoint import CheckpointError
    from types import SimpleNamespace

    class Crash(BaseException):
        pass

    def guards():
        return RunGuards(SimpleNamespace(max_tool_calls=3,timeout_seconds=30),
                         GuardPolicy(backoff_seconds=0,max_search_attempts=2),CancellationToken())

    args = dict(index_version_id="idx", document_version_id="a", query="同一检索",limit=1)
    backend = Mock(side_effect=[Crash(), TimeoutError(), ()])
    with checkpoint() as original, pytest.raises(Crash):
        guards().wrap_search(backend)(**args)
    mid = json.loads(json.dumps(original.data))
    with checkpoint(mid), pytest.raises(TimeoutError):
        resumed = guards()
        resumed.wrap_search(backend)(**args)
    assert backend.call_count==resumed.search_attempts==2
    with checkpoint(mid) as j:
        search = guards().wrap_search(backend)
        with pytest.raises(TimeoutError):
            search(**args)
        assert backend.call_count == 2
        assert search(**args)==()  # 另一逻辑步骤允许主动复查同一问题
        assert backend.call_count == 3
        j.ready()
    del mid["steps"][0]["result"]
    mid["steps"].pop()
    with checkpoint(mid), pytest.raises(CheckpointError) as exc:
        guards().wrap_search(backend)(**args)
    assert exc.value.code == "recovery_exhausted" and backend.call_count==3


def test_model_receipt_excludes_provider_metadata(wire):
    choice = dict(content="", reasoning_content="private", tool_calls=[
        dict(id="t1", type="function", extra="private",
             function=dict(name="list_reports", arguments="{}", extra="private"))])
    reply = response()
    reply.read.return_value = json.dumps(dict(choices=[dict(message=choice, finish_reason="tool_calls")],
                                              usage=dict(prompt_tokens=40, completion_tokens=10)))
    wire.return_value.getresponse.return_value = reply
    with checkpoint() as first, turn():
        client()._request([], "agent")
    assert "private" not in json.dumps(first.data)
    with checkpoint(first.data), turn():
        action = client()._request([], "agent")["tool_calls"][0]
        assert action == dict(id="t1", function=dict(name="list_reports", arguments="{}"))
    assert wire.call_count == 1
