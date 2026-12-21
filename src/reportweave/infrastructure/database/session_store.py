from uuid import UUID

from reportweave.agent.memory.session import SessionTurn
from .connection import Database
from .repositories.conversation_turns import TurnRepository


class PostgresSessionStore:
    """请求级适配器，读取有界历史，写入交给带有本次登录的提交函数。"""

    def __init__(self, db: Database, commit, max_turns: int = 20):
        """提交回调只在请求内存在。"""
        self.db, self.commit, self.max_turns = db, commit, max_turns

    def load(self, caller_id: str, session_id: str) -> tuple[SessionTurn, ...]:
        """返回脱离 ORM 的快照，TurnExecutor 按最新范围过滤后才组装上下文。"""
        with self.db.sessions() as s:
            rows = TurnRepository(s).recent(UUID(caller_id), UUID(session_id), self.max_turns)
            return tuple(SessionTurn.model_validate(
                {name: getattr(row, name) for name in SessionTurn.model_fields}
            ) for row in rows)

    def append(self, caller_id: str, session_id: str, turn: SessionTurn):
        """兼容基础 SessionStore 的纯文本交付。"""
        self.commit(caller_id, session_id, turn, None)

    def append_delivery(self, caller_id, session_id, turn, delivery):
        """结构化回答与轮次不可分开落库。"""
        self.commit(caller_id, session_id, turn, delivery)

    def clear(self, caller_id: str, session_id: str):
        """内部清理，不作为公开 HTTP 接口。"""
        with self.db.sessions.begin() as s:
            TurnRepository(s).clear(UUID(caller_id), UUID(session_id))
