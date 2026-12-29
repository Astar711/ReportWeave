"""共享的是通道健康状态，缺失通道与候选只属于当前查询。"""
from threading import Lock

from reportweave.agent.runtime.guards import current_control, RunStopped
from reportweave.observability import tracing as obs
from reportweave.reliability import Circuit, DependencyError, Fault, TRANSIENT, classify


def channel_circuits():
    return {key: Circuit() for key in ("bm25", "dense", "rerank")}


class Availability:
    def __init__(self, circuits):
        self.circuits = circuits
        self.failures = {}
        self._lock = Lock()

    def run(self, key, operation):
        control = current_control.get()

        def cancelled():
            return control is not None and control.token.cancelled()

        try:
            with self.circuits[key].permit(cancelled=cancelled):
                return operation()
        except Exception as error:
            if cancelled():
                raise RunStopped("cancelled", "检索已取消") from None
            cause = classify(error)
            if cause not in TRANSIENT and cause != Fault.OPEN:
                raise
            if control and not control.remaining():
                raise TimeoutError from None
            with self._lock:
                self.failures[key] = cause
            obs.trace.get_current_span().add_event("dependency.failure", {
                "rw.channel": key, "rw.cause": cause.value})
            return ()

    def check_recall(self, mode):
        expected = {"bm25", "dense"} if mode == "hybrid" else {mode}
        if expected.issubset(self.failures):
            # 只要仍有可调用的通道，允许上层做一次有界只读重试。
            reason = (Fault.OPEN if all(v == Fault.OPEN for v in self.failures.values())
                      else Fault.UNAVAILABLE)
            raise DependencyError("召回通道均不可用", reason)
