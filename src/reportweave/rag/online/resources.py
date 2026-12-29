"""单进程的检索资源边界。授权上下文只在问答执行期间有效。"""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from threading import Event, Lock
from time import monotonic
from typing import Callable

from reportweave.observability import tracing as obs


@dataclass(frozen=True)
class ReadScope:
    caller: str
    versions: frozenset[str]
    verify: Callable[[], None]
    allow_prefetch: bool = True


authorized = ContextVar("authorized_retrieval", default=None)


@contextmanager
def reading(scope):
    token = authorized.set(scope)
    try:
        yield
    finally:
        authorized.reset(token)


@contextmanager
def holding(lock, check, stage):
    """等候可取消，只在确实共享的资源上互斥。"""
    start = monotonic()
    while not lock.acquire(timeout=.05):
        check()
    try:
        obs.trace.get_current_span().add_event("retrieval.wait", {
            "rw.resource": stage, "rw.wait_ms": (monotonic() - start) * 1000})
        check()
        yield
    finally:
        lock.release()


class Serialized:
    """用于 Jieba 和编码器。原始模型保留给工作台离线实验。"""
    def __init__(self, target, lock, check):
        self.target, self.lock, self.check = target, lock, check

    def tokenize(self, text):
        with holding(self.lock, self.check, "tokenizer"):
            return self.target.tokenize(text)

    def embed(self, texts):
        with holding(self.lock, self.check, "embed"):
            return self.target.embed(texts)


class RankingCache:
    """按授权域缓存不可变排名。等待者独立检查时限，生产者失败后只唤醒，不传递失败。"""

    def __init__(self, capacity=128, ttl=60, clock=monotonic):
        if capacity < 0 or not 0 < ttl < float("inf"):
            raise ValueError("无效的候选缓存容量或期限")
        self.capacity, self.ttl, self.clock = capacity, ttl, clock
        self.entries = OrderedDict()
        self.inflight = {}
        self.lock = Lock()

    def get(self, key, produce, check):
        # 不保留用户 ID、查询原文或完整授权清单。
        key = sha256(repr(key).encode()).digest()
        span = obs.trace.get_current_span()
        while True:
            check()
            with self.lock:
                entry = self.entries.pop(key, None)
                if entry is not None and entry[0] > self.clock():
                    self.entries[key] = entry
                    span.add_event("retrieval.hit")
                    return entry[1]
                event = self.inflight.get(key)
                if event is None:
                    self.inflight[key] = Event()
                    break
            span.add_event("retrieval.join")
            while not event.wait(.05):
                check()
        try:
            span.add_event("retrieval.miss")
            value, complete = produce()
            check()
            if complete and value:
                with self.lock:
                    self.entries[key] = self.clock() + self.ttl, value
                    while len(self.entries) > self.capacity:
                        self.entries.popitem(last=False)
            return value
        finally:
            with self.lock:
                self.inflight.pop(key).set()
