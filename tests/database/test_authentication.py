from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from reportweave.application.identity import authentication
from reportweave.application.identity.authentication import Authentication
from reportweave.application.identity.user_management import UserManagement
from reportweave.domain.auth import AuthenticationError, PasswordChangeRequired
from reportweave.infrastructure.database.repositories.auth_sessions import AuthSessionRepository
from reportweave.infrastructure.security.tokens import hash_token

TEMP = "temporary-key-01"
NEW = "updated-secret-02"


def test_lifecycle(db):
    """首登限制、改密、伪造凭证、多端退出与全端撤销。"""
    auth = Authentication(db)
    user = UserManagement(db).create_user("lifecycle", "员工", TEMP)
    for name in ("unknown", user.username):
        with pytest.raises(AuthenticationError, match="用户名或密码错误"):
            auth.login(name, "bad")
    result = auth.login(user.username, TEMP)
    token = result.token.get_secret_value()
    assert token not in repr(result) and token not in result.model_dump_json()
    with pytest.raises(PasswordChangeRequired):
        auth.authenticate(token)
    with pytest.raises(AuthenticationError):
        auth.change_password(token, NEW, TEMP)
    with pytest.raises(ValueError):
        auth.change_password(token, TEMP, TEMP)
    auth.change_password(token, TEMP, NEW)
    with pytest.raises(AuthenticationError):
        auth.authenticate(token)
    a, b, c = [auth.login(user.username, NEW).token.get_secret_value() for _ in range(3)]
    assert auth.authenticate(a).caller_id == str(user.id)
    auth.logout(a)
    auth.logout(a)
    for invalid in (a, b + "x"):
        with pytest.raises(AuthenticationError):
            auth.authenticate(invalid)
    assert auth.authenticate(b).user_id == user.id
    auth.change_password(b, NEW, NEW + "again")
    for revoked in (b, c):
        with pytest.raises(AuthenticationError):
            auth.authenticate(revoked)


@pytest.mark.parametrize("first", ["disable", "login"])
def test_login_race(db, monkeypatch, first):
    """控制两个线程的交错顺序，禁用后不能留下可用的凭证。"""
    admin, auth = UserManagement(db), Authentication(db)
    user = admin.create_user("race-" + first, "员工", TEMP)
    paused, resume = Event(), Event()
    target, name = ((authentication, "verify_password") if first == "disable"
                    else (AuthSessionRepository, "create"))
    original = getattr(target, name)

    def pause(*args, **kwargs):
        """分别在校验结束或已持锁写入会话后暂停登录。"""
        result = original(*args, **kwargs)
        paused.set()
        assert resume.wait(10)
        return result

    monkeypatch.setattr(target, name, pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        login = pool.submit(auth.login, user.username, TEMP)
        assert paused.wait(10)
        disable = pool.submit(admin.disable_user, user.id)
        if first == "disable":
            disable.result(timeout=5)
        resume.set()
        disable.result(timeout=10)
        if first == "disable":
            with pytest.raises(AuthenticationError):
                login.result()
        else:
            digest = hash_token(login.result().token.get_secret_value())
            with db.sessions() as session:
                assert AuthSessionRepository(session).get_active_session(digest) is None
