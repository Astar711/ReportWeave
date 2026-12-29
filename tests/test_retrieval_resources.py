"""检索资源边界、候选复用及有序并行工具。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Event, Lock
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage

from reportweave.agent.context.budget import ContextBudget
from reportweave.agent.runtime.checkpoint import Journal, active, initial
from reportweave.agent.runtime.guards import CancellationToken, GuardPolicy, RunStopped
from reportweave.agent.runtime.loop import run_agent
from reportweave.agent.runtime.state import RunContext
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.rag.online.resources import RankingCache, ReadScope, Serialized, reading


def test_coalescing_waiter_exit_and_expiry():
    now = [1]
    cache = RankingCache(1,5,lambda: now[0])
    entered, release, waiting = Event(), Event(), Event()
    def leader():
        entered.set()
        assert release.wait(4)
        return (1,),True

    def waiter():
        if waiting.is_set():
            raise TimeoutError
        waiting.set()

    compute = Mock(side_effect=leader)
    with ThreadPoolExecutor(3) as pool:
        a = pool.submit(cache.get,"same",compute,lambda:None)
        assert entered.wait(2)
        b = pool.submit(cache.get,"same",compute,waiter)
        c = pool.submit(cache.get,"same",compute,lambda:None)
        with pytest.raises(TimeoutError):
            b.result(2)
        release.set()
        assert a.result()==c.result()==(1,)
    assert compute.call_count==1
    now[0] += 5
    assert cache.get("same",lambda:((2,),True),lambda:None)==(2,)
    assert cache.get("other",lambda:((3,),True),lambda:None)==(3,)
    assert len(cache.entries)==1
    assert cache.get("same",lambda:((4,),True),lambda:None)==(4,)


def test_failed_producer_wakes_and_releases_waiters():
    cache = RankingCache()
    entered,release = Event(),Event()
    def interrupted():
        entered.set()
        assert release.wait(3)
        raise RunStopped("cancelled","已取消")
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(cache.get,"shared",interrupted,lambda:None)
        assert entered.wait(2)
        b = pool.submit(cache.get,"shared",lambda:((2,),True),lambda:None)
        release.set()
        with pytest.raises(RunStopped):
            a.result()
        assert b.result()==(2,) and not cache.inflight


def test_gpu_wait_is_cancellable_and_no_leaked_slot():
    lock = Lock()
    backend = Mock()
    wrapper = Serialized(backend,lock,Mock(side_effect=TimeoutError))
    with lock, pytest.raises(TimeoutError):
        wrapper.embed(["a"])
    with pytest.raises(TimeoutError):
        wrapper.embed(["b"])
    assert not lock.locked() and not backend.embed.called


def execute(backend, queries=("收入","利润"), *, limit=4, cancel=None, verify=None, retry=1):
    def decide(history):
        if history[-1].type == "human":
            return AIMessage(content="",tool_calls=[
                dict(id=str(i),name="search_report_content",args=dict(query=q,report_year=2024,stock_code="000858"))
                for i,q in enumerate(queries)])
        return AIMessage(content="结束")
    model = Mock()
    model.bind_tools.return_value.invoke.side_effect=decide
    backend.parallel_safe=True
    ctx = RunContext(caller_id="u",index_version_id="idx",allowed_document_version_ids={"doc"},
                     max_model_calls=4,max_tool_calls=limit,timeout_seconds=8)
    with reading(ReadScope("u",frozenset({"doc"}),verify or Mock())):
        return run_agent("测试",model=model,context=ctx,scope=ReportScope("idx",(ScopedReport("000858",2024,"doc"),)),
                         budget=ContextBudget(context_window=8192,reserved_output=512,safety_margin=128),
                         counter=Mock(is_estimated=True,count_request=Mock(return_value=80)),
                         policy=GuardPolicy(parallel_reads=True,max_search_attempts=retry,backoff_seconds=0),
                         cancellation=cancel,search_service=backend)


@contextmanager
def recorded(data=None,save=None):
    journal = Journal(data or initial("idx",["doc"],"cfg"),save or Mock(),None)
    token=active.set(journal)
    try:
        yield journal
    finally:
        active.reset(token)


def test_pair_order_and_one_timeout():
    finished = Event()
    order = []
    def lookup(**kw):
        if kw["query"]=="收入":
            assert finished.wait(2)
            order.append("first")
            return ()
        order.append("second")
        finished.set()
        raise TimeoutError
    with recorded() as journal:
        result=execute(lookup)
        journal.ready()
    assert order==["second","first"]
    assert result.state.search_attempts==2 and result.state.tool_calls==2
    replies = [reply for _,reply in result.tool_exchanges()]
    assert [m.tool_call_id for m in replies]==["0","1"]
    assert "timeout" in replies[1].content and "timeout" not in replies[0].content
    with recorded(journal.data) as replay:
        backend = Mock()
        again = execute(backend)
        assert not backend.called and replay.reused==2
        assert [r.content for _,r in again.tool_exchanges()]==[r.content for r in replies]


def test_budget_and_recheck_block_entire_pair():
    backend = Mock(return_value=())
    assert execute(backend,limit=1).state.status=="budget_exhausted"
    assert execute(backend,verify=Mock(side_effect=PermissionError)).state.status=="failed"
    assert not backend.called


def test_repeated_query_sequential_and_distinct_pairs_bounded():
    seen=[]
    def lookup(**kw):
        seen.append(kw["query"])
        return ()
    with recorded() as journal:
        result=execute(lookup,("相同","相同"))
        assert all("pair" not in step for step in journal.data["steps"])
    assert result.state.tool_calls == len(seen) == 2
    gate=Barrier(2)
    def pair(**kw):
        gate.wait(2)
        return ()
    result=execute(pair,("a","b","c","d"))
    assert [x.tool_call_id for _,x in result.tool_exchanges()]==["0","1","2","3"]
    assert result.state.search_attempts==4 and not gate.broken


def test_cancel_discards_parallel_results():
    token=CancellationToken()
    def lookup(**kw):
        if kw["query"]=="利润":
            token.cancel()
        else:
            assert token.wait(2)
        return ()
    assert execute(lookup,cancel=token).state.status=="cancelled"


def test_crash_after_pair_reservation_keeps_both_attempts():
    import copy
    class Crash(BaseException):
        pass
    snapshots=[]
    def save(data,spend):
        snapshots.append(copy.deepcopy(data))
        raise Crash
    backend=Mock(return_value=())
    with recorded(save=save), pytest.raises(Crash):
        execute(backend)
    assert not backend.called
    with recorded(snapshots[0]) as journal:
        result=execute(backend,retry=2)
        journal.ready()
    assert backend.call_count==2 and result.state.search_attempts==4
    assert [s["attempts"] for s in journal.data["steps"]]==[2,2]


def test_failed_parallel_item_retries_only_itself():
    seen=[]
    def backend(**kw):
        q=kw["query"]
        seen.append(q)
        if q=="利润" and seen.count(q)==1:
            raise ConnectionError
        return ()
    with recorded() as journal:
        result=execute(backend,retry=2)
        journal.ready()
    assert result.state.status=="completed" and result.state.search_attempts==3
    assert seen.count("收入")==1 and seen.count("利润")==2
    assert [s["attempts"] for s in journal.data["steps"]]==[1,2]


def test_deterministic_barriers_share_next_durable_write():
    from copy import deepcopy
    snapshots=[]
    with recorded(save=lambda d,s:snapshots.append(deepcopy(d))) as journal:
        journal.barrier("runtime","cfg")
        journal.barrier("history",[])
        journal.barrier("requirements",{})
        assert not snapshots
        journal.search(Mock(search_attempts=0,policy=Mock(max_search_attempts=1)),
                       dict(document_version_id="doc",limit=1),lambda n,before:before(n) or ())
        assert [i["kind"] for i in snapshots[0]["steps"]]==["runtime","history","requirements","search"]
        assert snapshots[0]["steps"][-1]["attempts"]==1 and "result" not in snapshots[0]["steps"][-1]
        journal.barrier("verified","answer")
        journal.ready()
        assert len(snapshots)==3 and snapshots[-1]["steps"][-1]["result"] is True
