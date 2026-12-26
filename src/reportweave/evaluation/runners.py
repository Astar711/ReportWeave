"""只在离线运行保存公开题库的候选内容，不修改线上会话。"""

from contextlib import contextmanager
from dataclasses import replace
from time import monotonic

from pydantic import TypeAdapter

from reportweave.agent.memory.session import InMemorySessionStore
from reportweave.agent.runtime.events import InMemoryEventSink
from reportweave.application.answering.assembler import Delivery
from reportweave.interfaces.online import LOCAL_USER
from reportweave.interfaces.runtime import build_chat
from reportweave.observability import tracing


def capture(search, output, k):
    """按文档去重候选原块，保存各阶段前 K 个 ID 以备离线复核。"""

    def observe(request, stages):
        """一条记录对应一次指定文档的真实搜索。"""
        chunks = {}
        ranks = {}
        for stage, items in stages.items():
            ranks[stage] = [c.chunk_id for c in items[:k]]
            for c in items[:k]:
                chunks[c.chunk_id] = dict(
                    text=c.text,
                    pages=[s.pdf_page for s in c.sources],
                    usage=c.usage,
                    row=c.row_evidence.model_dump(mode="json") if c.row_evidence else None,
                )
        output.append(dict(doc=request.document_version_id, query=request.query, ranks=ranks, chunks=chunks))

    return replace(search, observe_ranks=observe)


def run_search(case, search, versions, k, facts):
    """按给定的报告范围逐份检索，不把答案、原页或引用输入检索器。"""
    searches = []
    service = capture(search, searches, k)
    for doc in sorted({facts[key]["sources"][0]["doc"] for key in case.targets}):
        service(
            index_version_id=search.reader.index_version_id,
            document_version_id=versions[doc],
            query=case.question,
            limit=k,
        )
    return dict(searches=searches)


def measure_judge(judge, model, stage="judge"):
    """仅在离线会话中按调用前后差值归集生成与评审费用。"""

    def measured(*args, **kwargs):
        """供应商缺少计费信息时保留未知。"""
        state = tracing.current.get()
        before = dict(state.totals) if state else {}
        start = len(model.calls)
        try:
            return judge(*args, **kwargs)
        finally:
            if (
                state
                and len(model.calls) == start + 1
                and model.calls[-1].get("stage") == stage
                and state.totals.get("priced_calls", 0) - before.get("priced_calls", 0) == 1
            ):
                for field in ("cost_low_usd", "cost_high_usd"):
                    model.calls[-1][field] = state.totals[field] - before.get(field, 0)

    return measured


def run_agent(case, search, versions, documents, access, model, *, names=None, fast_path=True,
              questions=None, prepare_chat=None):
    """一题一会话，多轮共享历史。撤权题在追问前移除整家公司，防止从比较列合法取值。"""
    turns = []
    allowed = set(versions.values())

    def resolve(user):
        """每次复查都应用当前模拟授权。"""
        ctx, manifest = access(user)
        return ctx.model_copy(
            update={"allowed_document_version_ids": frozenset(allowed & ctx.allowed_document_version_ids)}
        ), manifest

    sink = InMemoryEventSink()
    searches = []
    from reportweave.infrastructure.companies import company_names

    registry = names if names is not None else company_names()
    active = {doc[:6]: registry[doc[:6]] for doc in versions if doc[:6] in registry}
    chat = build_chat(
        documents, capture(search, searches, 20), resolve, model, sink, InMemorySessionStore(max_turns=100), names=active
    )
    chat.fast_path = fast_path
    if prepare_chat is not None:
        prepare_chat(chat, case.id)
    if getattr(chat.verifier, "compose", None):
        chat.verifier.compose = measure_judge(chat.verifier.compose, model, "compose")
    if chat.verifier.judge:
        chat.verifier.judge = measure_judge(chat.verifier.judge, model)
    actions = []

    @contextmanager
    def inspect_actions(call):
        """仅离线保存模型提出的工具参数和候选回答，供核对修复前后的变化。"""
        yield
        if call.kind == "model" and call.result is not None:
            actions.append(
                dict(
                    round=call.round_number,
                    tools=call.result.tool_calls,
                    candidate=None if call.result.tool_calls else call.result.content,
                )
            )

    chat.middleware = (*chat.middleware, inspect_actions)
    for q in (questions if questions is not None else filter(None, (case.previous, case.question))):
        if case.denied and q == case.question:
            allowed.difference_update(v for d, v in versions.items() if d.startswith(case.denied[:6]))
        searches.clear()
        actions.clear()
        sink.events.clear()
        state = tracing.begin_task()
        start = monotonic()
        outcome = "failed"
        try:
            with tracing.task_scope(state):
                result = chat.execute_turn(
                    q, caller_id=LOCAL_USER, session_id=case.id, request_access=resolve
                )
                outcome = result.state.status
        finally:
            tracing.finish_task(state, outcome)
        events = [
            dict(name=e.tool_name, status=e.status) for e in sink.events if e.event_type == "tool_finished"
        ]
        delivery = TypeAdapter(Delivery).dump_python(result.delivery, mode="json") if result.delivery else {}
        decisions = [
            dict(stage=e.event_type, status=e.status)
            for e in sink.events
            if e.event_type in ("verification", "repair", "delivery")
        ]
        turns.append(
            dict(
                answer=result.answer,
                delivery=delivery,
                allowed=sorted(allowed),
                actions=list(actions),
                decisions=decisions,
                diagnostics=result.diagnostics,
                searches=list(searches),
                tools=events,
                trace_id=state.trace_id,
                usage=state.totals,
                seconds=round(monotonic() - start, 3),
                state=result.state.model_dump(mode="json"),
            )
        )
        if not result.answer:
            break
    return dict(turns=turns, calls=model.calls)
