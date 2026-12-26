"""进程内会话记忆。应用层负责确认身份、复核历史权限并选择可交付的问答。"""

from collections import OrderedDict
from datetime import UTC, datetime
from threading import Lock
from typing import Protocol, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from reportweave.agent.runtime.state import NonEmptyText
from .lifecycle import Change, SessionState
from reportweave.domain.answers import Fact


class EvidenceRef(BaseModel):
    """仅保存证据位置，避免复制检索正文。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_version_id: NonEmptyText
    chunk_id: NonEmptyText


class FocusItem(BaseModel):
    """同一条交付事实的定位维度，按交付顺序保存，不复制历史金额。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    code: str
    year: int
    metric: str
    basis: str | None = None
    unit: str | None = None
    report_year: int | None = None


class TurnMemory(BaseModel):
    """当前轮次的焦点与编辑记录。可选摘要只供导航。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    number: int = Field(ge=1)
    focus: str = ""
    targets: tuple[FocusItem, ...] = Field(default=(), max_length=8)
    # 派生提示随本轮原文一起存取、撤销和鉴权，不独立成为证据。
    summary: str = Field(default="", max_length=240)
    single_fact: tuple[str, int, str, str | None] | None = None
    quote: str = Field(default="", max_length=80)
    removed: str | None = None
    retire: bool = False
    event: Change | None = None
    state: SessionState | None = None
    exposed: tuple[str, ...] = ()
    declared: tuple[str, ...] = ()


class SessionTurn(BaseModel):
    """一次已交付问答。授权来源还应覆盖目录信息及从上轮继承的内容。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: NonEmptyText
    question: NonEmptyText
    answer: NonEmptyText
    index_version_id: NonEmptyText
    # 显式空集合表示确认未依赖年报，不能把来源未知当作空集合。
    document_version_ids: frozenset[NonEmptyText]
    memory: TurnMemory | None = None
    memory_vector: str | None = Field(default=None, repr=False)
    evidence_refs: tuple[EvidenceRef, ...] = ()
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def check_sources(self) -> Self:
        if any(ref.document_version_id not in self.document_version_ids for ref in self.evidence_refs):
            raise ValueError("证据所属年报未列入授权来源")
        return self


def bounded_history(history):
    """在应用已筛选的视图里，核心最多两轮，普通上下文最多四轮。"""
    core = [t.run_id for t in history if t.memory and t.memory.quote][-2:]
    recent = [t.run_id for t in history if t.run_id not in core][-4:]
    return tuple(t for t in history if t.run_id in core or t.run_id in recent)


class SessionStore(Protocol):
    """按用户和会话隔离。读取结果按提交顺序排列，仍需应用层复核授权。"""

    def load(self, caller_id: str, session_id: str) -> tuple[SessionTurn, ...]: ...

    def append(self, caller_id: str, session_id: str, turn: SessionTurn) -> None: ...

    def clear(self, caller_id: str, session_id: str) -> None: ...


def _key(caller_id: str, session_id: str) -> tuple[str, str]:
    for value in (caller_id, session_id):
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError("用户和会话 ID 必须是非空且无首尾空白的字符串")
    return caller_id, session_id


class InMemorySessionStore:
    """会话按最近访问淘汰，轮次按提交先后淘汰。锁只保护存储操作。"""

    def __init__(self, *, max_sessions: int = 1000, max_turns: int = 20):
        if any(type(n) is not int or n < 1 for n in (max_sessions, max_turns)):
            raise ValueError("会话数和每个会话的轮数上限必须是正整数")
        self._max_sessions = max_sessions
        self._max_turns = max_turns
        self._sessions: OrderedDict[tuple[str, str], OrderedDict[str, tuple[SessionTurn, tuple[Fact, ...]]]] = OrderedDict()
        self._lock = Lock()

    def load(self, caller_id: str, session_id: str) -> tuple[SessionTurn, ...]:
        key = _key(caller_id, session_id)
        with self._lock:
            turns = self._sessions.get(key)
            if turns is None:
                return ()
            self._sessions.move_to_end(key)
            return tuple(t for t, _ in turns.values())

    def comparison_facts(self, caller_id, session_id, scope, ids):
        """CLI 随轮次原子保存核验事实，按同一会话、索引及当前文档范围回读。"""
        visible = {r.document_version_id for r in scope.reports}
        with self._lock:
            turns = self._sessions.get(_key(caller_id, session_id), {})
            return {rid: facts for rid, (t, facts) in turns.items() if rid in ids
                    and t.index_version_id == scope.index_version_id and t.document_version_ids <= visible}

    def append(self, caller_id: str, session_id: str, turn: SessionTurn) -> None:
        self.append_delivery(caller_id, session_id, turn, None)

    def append_delivery(self, caller_id, session_id, turn, delivery):
        """淘汰或清除时一并移除事实，待复核交付不参与比较。"""
        facts = () if getattr(delivery, "pending_review", ()) else tuple(getattr(delivery, "facts", ()))
        key = _key(caller_id, session_id)
        if not isinstance(turn, SessionTurn):
            raise TypeError("只允许写入 SessionTurn")
        with self._lock:
            turns = self._sessions.setdefault(key, OrderedDict())
            previous = turns.get(turn.run_id)
            if previous is not None:
                # 同一结果重建时创建时间可能不同，保留首次提交的时间和位置。
                if previous != (turn.model_copy(update={"created_at": previous[0].created_at}), facts):
                    raise ValueError("同一 run_id 的问答或来源冲突")
                return
            turns[turn.run_id] = (turn, facts)
            if len(turns) > self._max_turns:
                turns.popitem(last=False)
            self._sessions.move_to_end(key)
            if len(self._sessions) > self._max_sessions:
                self._sessions.popitem(last=False)

    def clear(self, caller_id: str, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(_key(caller_id, session_id), None)
