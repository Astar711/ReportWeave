import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from reportweave.domain.users import UserStatus
from reportweave.infrastructure.database.repositories.users import UserRepository


def test_employee(session):
    """验证账户快照、凭据隔离、分页和状态更新。"""
    users = UserRepository(session)
    user = users.create("alice", "员工", "original")
    assert user.must_change_password and "password_hash" not in user.model_dump()
    assert users.list_users(limit=1) == [user]
    users.update_password_hash(user.id, "changed", must_change=False)
    users.update_last_login(user.id)
    users.update_status(user.id, UserStatus.DISABLED)
    updated = users.get_by_username("alice")
    assert updated.status == UserStatus.DISABLED and updated.last_login_at
    assert not updated.must_change_password
    assert users.get_credentials("alice").password_hash.get_secret_value() == "changed"


def test_unique(session):
    """并发场景下仍由唯一约束兜底。"""
    users = UserRepository(session)
    users.create("same", "员工", "hash")
    with pytest.raises(IntegrityError):
        users.create("same", "重复", "hash")


def test_state_constraint(session):
    """直接写 SQL 也不能绕过状态约束。"""
    user = UserRepository(session).create("state", "员工", "hash")
    with pytest.raises(IntegrityError):
        session.execute(text("UPDATE users SET status='bad' WHERE id=:id"), {"id": user.id})
