"""业务只传固定阶段、数量与受控枚举，禁止导出异常正文及模型输入输出。"""
from dotenv import dotenv_values
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from threading import Thread

from openinference.semconv.trace import SpanAttributes as Attr
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

log = logging.getLogger(__name__)


def _provider():
    """独立 Provider，避免向宿主的第三方 exporter 意外转发企业数据。"""
    return TracerProvider(resource=Resource({"service.name": "reportweave", "openinference.project.name": "ReportWeave"}),
                          shutdown_on_exit=False)


provider = _provider()


def configure():
    """本机批量导出，禁用时仍生成可用于任务关联的标识。"""
    global provider
    provider = _provider()
    if os.getenv("RW_TRACE_ENABLED", "1") == "0":
        return
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        key = os.getenv("RW_PHOENIX_API_KEY") or dotenv_values(".env.phoenix").get("RW_PHOENIX_API_KEY")
        if not key:
            log.warning("Phoenix API key missing, local diagnostics only")
            return
        exporter = OTLPSpanExporter(headers={"Authorization": "Bearer " + key}, endpoint="http://127.0.0.1:6006/v1/traces", timeout=2)
        provider.add_span_processor(BatchSpanProcessor(exporter, max_queue_size=2048,
                                                      max_export_batch_size=128, schedule_delay_millis=1000))
    except Exception:
        log.warning("Phoenix exporter unavailable")


def shutdown():
    """限时排空队列，避免平台故障延长退出时间。"""
    worker = Thread(target=provider.shutdown, daemon=True)
    worker.start()
    worker.join(3)
    if worker.is_alive():
        log.warning("Phoenix flush deadline exceeded")


@dataclass
class TaskTrace:
    """在同一问答的不同上下文间共享计数，工作线程完成后再读取摘要。"""
    root: trace.Span
    reason: str = ""
    first: str = ""
    run_id: str = ""
    totals: dict = field(default_factory=dict)
    attempts: int = 0

    @property
    def trace_id(self):
        """提供固定宽度的检索键。"""
        return format(self.root.get_span_context().trace_id, "032x")


current = ContextVar[TaskTrace | None]("rw_trace", default=None)


def begin_task():
    """独立根节点不受短生命周期 HTTP 或 SSE 连接支配。"""
    root = provider.get_tracer("reportweave").start_span(
        "chat.task", context=Context(), attributes={Attr.OPENINFERENCE_SPAN_KIND: "CHAIN"})
    return TaskTrace(root)


def failure(code):
    """保留首次异常和最近阻断原因，修复成功时最终状态单独判定。"""
    state = current.get()
    if state:
        state.first = state.first or code
        state.reason = code
    trace.get_current_span().add_event("failure", {"rw.code": code})


def finish_task(state, status):
    """只结束一次逻辑任务；成功修复不计为失败。"""
    root = state.root
    root.set_attribute("rw.status", status)
    if state.first:
        root.set_attribute("rw.first_issue", state.first)
    if status in {"failed", "timed_out", "denied"}:
        root.set_status(trace.StatusCode.ERROR)
        root.set_attribute("rw.blocker", state.reason or "unknown")
    if calls := state.totals.get("calls"):
        root.set_attribute("rw.usage_complete", calls == state.totals.get("measured_calls", 0))
        root.set_attribute("rw.cost_complete", calls == state.totals.get("priced_calls", 0))
    for key, value in state.totals.items():
        root.set_attribute("rw." + key, value)
    log.info("task trace=%s run=%s status=%s reason=%s", state.trace_id, state.run_id,
             status, state.reason if status == "failed" else "")
    root.end()


@contextmanager
def span(name, kind="CHAIN", **attrs):
    """禁止 SDK 自动保存异常消息、堆栈和可能包含敏感信息的参数。"""
    with provider.get_tracer("reportweave").start_as_current_span(
        name, attributes={Attr.OPENINFERENCE_SPAN_KIND: kind, **attrs},
        record_exception=False, set_status_on_exception=False,
    ) as node:
        try:
            yield node
        except BaseException as exc:
            node.set_status(trace.StatusCode.ERROR)
            node.set_attribute("error.type", type(exc).__name__)
            from reportweave.agent.runtime.guards import RunStopped, current_control
            control = current_control.get()
            if control and control.token.cancelled():
                failure("cancelled")
            elif isinstance(exc, RunStopped):
                failure(exc.status)
            elif name == "delivery.commit":
                failure("access" if isinstance(exc, PermissionError) else "persistence")
            elif name == "verification.judge":
                failure("judge_error")
            elif name == "requirements.extract":
                failure("extraction_error")
            elif name == "agent.inference" and not isinstance(exc, TimeoutError):
                failure("model_error")
            elif name == "rag.search":
                failure("retrieval_error")
            raise


def observed(name, kind="CHAIN", *, count=False):
    """同步业务边界装饰器，不读取调用入参和结果正文。"""
    def wrap(fn):
        """保留业务函数签名。"""
        @wraps(fn)
        def call(*args, **kwargs):
            """仅显式声明为集合的结果记录数量。"""
            with span(name, kind) as node:
                result = fn(*args, **kwargs)
                if count:
                    node.set_attribute("rw.count", len(result))
                    if name.startswith("verification.check_") and result:
                        failure(name.split("check_")[1] + "_mismatch")
                return result
        return call
    return wrap


def decision(result):
    """只采集内部定义的规则类别，评审模型返回的自由文本绝不透传。"""
    state = current.get()
    if not state:
        return
    state.attempts += 1
    # 仅记录受控的评审分类，绝不把模型任意输出作为标签。
    allowed = {"missing_evidence", "wrong_year", "wrong_company", "wrong_amount",
               "missing_requirement", "citation_error", "invalid_review", "invalid_answer", "incomplete"}
    categories = sorted({i.code if i.code in allowed else "other" for i in result.issues})
    if categories:
        trace.get_current_span().set_attribute("rw.issue_categories", categories)
    code = "passed"
    if result.issues:
        raw = result.issues[0].code
        code = raw if raw in {"invalid_answer", "invalid_review", "incomplete", "retrieval_error"} else "judge_" + result.status
        if code == "incomplete" and state.reason.endswith("_mismatch"):
            code = state.reason
        failure(code)
    elif result.status == "pass":
        state.reason = ""
    trace.get_current_span().add_event("verification.decision", {
        "rw.verdict": result.status, "rw.rule": code, "rw.attempt": state.attempts,
        "rw.repairable": result.status == "repair", "rw.issues": len(result.issues)})


@contextmanager
def task_scope(state):
    """释放提交协程自己的上下文，子任务保存创建时的副本。"""
    token = current.set(state)
    try:
        with trace.use_span(state.root, record_exception=False, set_status_on_exception=False):
            yield
    finally:
        current.reset(token)


def diagnostics():
    """只把脱敏的运行标识与原因码写入业务表。"""
    state = current.get()
    return dict(trace_id=state.trace_id, failure_code=state.reason or "unknown",
                attempted_run_id=state.run_id or None) if state else {}


def classify(exc):
    """只依据异常类型分类，避免把异常文本当作用户提示。"""
    if type(exc).__name__ in {"QueueFull", "RequestConflict", "InProgress"}:
        return "admission"
    from reportweave.agent.runtime.checkpoint import CheckpointError
    if isinstance(exc, CheckpointError):
        return exc.code
    from reportweave.reliability import classify as reason
    return reason(exc).value


@contextmanager
def cli_task():
    """为独立命令行进程开启一条追踪，同时保留现有 SQLite 审计。"""
    configure()
    state = begin_task()
    status = {"outcome": "failed"}
    try:
        with task_scope(state):
            yield status
    finally:
        finish_task(state, status["outcome"])
        shutdown()
