"""提前执行同批只读检索。所有工具回执、预算、顺序和持久化仍由主线程管理。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context

from pydantic import ValidationError

from reportweave.agent.tools.contracts import DeliverySearchInput, SearchReportInput
from reportweave.domain.report_scope import ReportVersionConflict
from reportweave.observability import tracing as obs
from reportweave.rag.online.resources import authorized
from reportweave.reliability import allow_partial
from .checkpoint import active
from .guards import RunStopped


def requests(calls, scope, guards):
    """严格沿用工具的授权解析和输入契约。相同查询、无权限或可能被重复保护拦截时顺序执行。"""
    schema = DeliverySearchInput if guards.policy.row_delivery == "agent" else SearchReportInput
    batch = []
    for call in calls:
        try:
            p = schema.model_validate(call["args"])
            version = scope.resolve(p.stock_code, p.report_year)
        except (ValidationError, ReportVersionConflict):
            return None
        if not version or guards.seen(call):
            return None
        item = dict(index_version_id=scope.index_version_id, document_version_id=version, query=p.query, limit=p.limit)
        if item in batch:
            return None
        batch.append(item)
    return batch


@contextmanager
def read_pair(calls, scope, service, guards):
    """最多一个额外线程。只为可信、无共享财务状态的报告检索提前计算第二项。"""
    access = authorized.get()
    journal = active.get()
    if (len(calls) != 2 or not access or not access.allow_prefetch or getattr(service, "parallel_safe", False) is not True
            or any(c["name"] != "search_report_content" for c in calls)
            or (journal and (journal.financial or journal.cursor != len(journal.data["steps"])))):
        yield
        return
    params = requests(calls, scope, guards)
    if not params:
        yield
        return
    guards.check()
    access.verify()
    if journal:
        journal.reserve_pair(params)

    def second():
        with obs.span("rag.parallel_read", "RETRIEVER"), guards.attempt():
            binding = allow_partial.set(guards.policy.allow_degraded_search)
            try:
                return service(**params[1])
            finally:
                allow_partial.reset(binding)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="rw-read") as pool:
        obs.trace.get_current_span().add_event("retrieval.pair")
        guards.prepared = [(params[0], None), (params[1], pool.submit(copy_context().run, second))]
        try:
            yield
            if guards.prepared:
                raise RunStopped("failed", "批次回执缺失")
        finally:
            guards.prepared = []
