from datetime import timedelta
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..models import AuthSessionModel as Login, UserModel


@dataclass(frozen=True)
class LoginRef:
    """仅由服务端从任务行构造。外部传入的字符串永远只走 Cookie 摘要校验。"""
    id: UUID


def login_key(token):
    from reportweave.infrastructure.security.tokens import hash_token
    return token if isinstance(token, LoginRef) else hash_token(token)


def _matches(key):
    return Login.id == key.id if isinstance(key, LoginRef) else Login.token_hash == key


class AuthSessionRepository:
    """只接收令牌摘要，事务由调用方控制。"""

    def __init__(self, session: Session):
        """复用账户操作所在的短事务。"""
        self.session = session

    def create(self, user_id: UUID, digest: str, ttl: timedelta) -> Login:
        """用数据库时钟确定绝对过期时间。"""
        row = Login(user_id=user_id, token_hash=digest, expires_at=func.clock_timestamp() + ttl)
        self.session.add(row)
        self.session.flush()
        return row

    def resolve_identity(self, digest: str | LoginRef) -> tuple[UUID, bool] | None:
        """单条语句检查登录和账户状态，避免两次读取之间发生撤销。"""
        query = select(UserModel.id, UserModel.must_change_password).join(Login).where(
            _matches(digest), Login.revoked_at.is_(None),
            Login.expires_at > func.clock_timestamp(), UserModel.status == "active",
        )
        row = self.session.execute(query).one_or_none()
        return (row.id, row.must_change_password) if row else None

    def get_active_session(self, digest: str | LoginRef, *, lock: bool = False, shared: bool = False) -> Login | None:
        """截止时刻即失效，改密时锁住会话防止并发退出。"""
        query = select(Login).where(_matches(digest), Login.revoked_at.is_(None),
                                    Login.expires_at > func.clock_timestamp())
        if lock or shared:
            # 问答只要求阻止撤销，FOR SHARE 兼容调度更新触发的外键 KEY SHARE 锁。
            query = query.with_for_update(read=shared and not lock)
        return self.session.scalar(query)

    def revoke(self, digest: str) -> None:
        """幂等退出当前设备，保留第一次撤销的时间。"""
        self.session.execute(update(Login).where(Login.token_hash == digest, Login.revoked_at.is_(None))
                             .values(revoked_at=func.clock_timestamp()))

    def revoke_all(self, user_id: UUID) -> None:
        """用于禁用、重置和改密，调用前先锁账户。"""
        self.session.execute(update(Login).where(Login.user_id == user_id, Login.revoked_at.is_(None))
                             .values(revoked_at=func.clock_timestamp()))
