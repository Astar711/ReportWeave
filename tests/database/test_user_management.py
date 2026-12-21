import pytest

from reportweave.application.identity.authentication import Authentication
from reportweave.application.identity.user_management import UserManagement
from reportweave.domain.auth import AuthenticationError
from reportweave.infrastructure.database.repositories.auth_sessions import AuthSessionRepository
from reportweave.infrastructure.database.repositories.users import UserRepository
from reportweave.infrastructure.security.tokens import hash_token

TEMP = "temporary-key-01"


def test_employee_controls(db):
    """重名拒绝、启用不复活旧登录、重置强制改密。"""
    admin, auth = UserManagement(db), Authentication(db)
    user = admin.create_user("controls", "员工", TEMP)
    with pytest.raises(ValueError, match="用户名已存在"):
        admin.create_user(user.username, "重名", TEMP)
    first = auth.login(user.username, TEMP).token.get_secret_value()
    admin.disable_user(user.id)
    with pytest.raises(AuthenticationError):
        auth.login(user.username, TEMP)
    admin.enable_user(user.id)
    with db.sessions() as session:
        assert AuthSessionRepository(session).get_active_session(hash_token(first)) is None
    next_token = auth.login(user.username, TEMP).token.get_secret_value()
    admin.reset_password(user.id, TEMP + "reset")
    with pytest.raises(AuthenticationError):
        auth.login(user.username, TEMP)
    assert auth.login(user.username, TEMP + "reset").must_change_password
    with db.sessions() as session:
        assert AuthSessionRepository(session).get_active_session(hash_token(next_token)) is None


def test_revoke_failure_rolls_back(db, monkeypatch):
    """撤销中途故障，状态和会话同时回滚。"""
    admin = UserManagement(db)
    user = admin.create_user("atomic-control", "员工", TEMP)
    token = Authentication(db).login(user.username, TEMP).token.get_secret_value()
    original = AuthSessionRepository.revoke_all

    def fail(repo, user_id):
        """在真实 UPDATE 后模拟故障。"""
        original(repo, user_id)
        raise RuntimeError("撤销失败")

    monkeypatch.setattr(AuthSessionRepository, "revoke_all", fail)
    with pytest.raises(RuntimeError):
        admin.disable_user(user.id)
    with db.sessions() as session:
        assert UserRepository(session).get_by_id(user.id).status == user.status
        assert AuthSessionRepository(session).get_active_session(hash_token(token))
