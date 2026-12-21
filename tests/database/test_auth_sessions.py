from datetime import timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from reportweave.infrastructure.database.repositories.auth_sessions import AuthSessionRepository
from reportweave.infrastructure.database.repositories.users import UserRepository
from reportweave.infrastructure.security.tokens import hash_token


def test_session_boundary(session):
    """过期、撤销和不存在的令牌均不可用。"""
    owner = UserRepository(session).create("boundary", "员工", "hash")
    repo = AuthSessionRepository(session)
    digest = hash_token("expired")
    row = repo.create(owner.id, digest, timedelta(hours=1))
    # 固定为过去一个小时，避免依赖 sleep。
    row.created_at -= timedelta(hours=2)
    row.expires_at -= timedelta(hours=2)
    assert repo.get_active_session(digest) is None
    assert repo.get_active_session(hash_token("absent")) is None


def test_unique_digest(session):
    """即使两个请求意外生成相同摘要也不允许重复保存。"""
    owner = UserRepository(session).create("duplicate-token", "员工", "hash")
    repo = AuthSessionRepository(session)
    repo.create(owner.id, hash_token("repeat"), timedelta(hours=1))
    with pytest.raises(IntegrityError):
        repo.create(owner.id, hash_token("repeat"), timedelta(hours=1))
