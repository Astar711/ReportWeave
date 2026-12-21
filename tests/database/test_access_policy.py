from concurrent.futures import ThreadPoolExecutor

import pytest

from reportweave.application.authorization.access_policy import AccessPolicy
from reportweave.application.identity.user_management import EmployeeManagement, UserManagement
from reportweave.domain.access import AccessDenied, Permission, Role
from reportweave.domain.auth import AuthenticationError


def test_authority(access_db, enterprise, employee_factory):
    """有效凭证不等于操作许可，叠加角色不自动扩大阅读范围。"""
    e = enterprise
    uid, token = employee_factory()
    with pytest.raises(AccessDenied):
        e.access.get_access_scope(token, Permission.CHAT)
    with pytest.raises(AuthenticationError):
        e.access.get_access_scope("fake", Permission.CHAT)
    with pytest.raises(AccessDenied):
        e.access.roles.set_role(e.token, uid, Role.SYSTEM_ADMIN, enabled=True)
    with pytest.raises(AccessDenied):
        EmployeeManagement(access_db, e.token).disable_user(uid)
    with pytest.raises(AccessDenied):
        e.access.get_access_scope(e.admin, Permission.READ)
    for role in (Role.KNOWLEDGE_ADMIN, Role.EMPLOYEE, Role.EMPLOYEE):
        e.access.roles.set_role(e.admin, uid, role, enabled=True)
    scope = e.access.get_access_scope(token, Permission.CHAT)
    assert Permission.CREATE in scope.permissions and not scope.document_version_ids
    e.access.roles.set_role(e.admin, uid, Role.EMPLOYEE, enabled=False)
    with pytest.raises(AccessDenied):
        e.access.get_access_scope(token, Permission.CHAT)


def test_admin_safety(access_db, root_admin, employee_factory):
    """重复初始化、自我提权及并发禁用最后管理员均被阻止。"""
    access = AccessPolicy(access_db)
    uid, token = root_admin
    other, _ = employee_factory()
    with pytest.raises(AccessDenied):
        access.roles.bootstrap_admin(other)
    with pytest.raises(AccessDenied):
        access.roles.set_role(token, uid, Role.EMPLOYEE, enabled=True)
    with pytest.raises(AccessDenied):
        access.roles.set_role(token, uid, Role.SYSTEM_ADMIN, enabled=False)
    access.roles.set_role(token, other, Role.SYSTEM_ADMIN, enabled=True)
    users = UserManagement(access_db)
    with ThreadPoolExecutor(2) as pool:
        results = [pool.submit(users.disable_user, target) for target in (uid, other)]
        assert sum(isinstance(r.exception(timeout=10), AccessDenied) for r in results) == 1
    users.enable_user(uid)
    users.enable_user(other)
    # 被禁用者的原凭证已撤销，必须为后续测试恢复管理员登录。
    from datetime import timedelta
    from reportweave.infrastructure.database.repositories.auth_sessions import AuthSessionRepository
    from reportweave.infrastructure.security.tokens import hash_token
    from reportweave.infrastructure.database.models import AuthSessionModel
    from sqlalchemy import delete
    with access_db.sessions.begin() as s:
        s.execute(delete(AuthSessionModel).filter_by(user_id=uid))
        AuthSessionRepository(s).create(uid, hash_token(token), timedelta(hours=1))
    access.roles.set_role(token, other, Role.SYSTEM_ADMIN, enabled=False)


def test_grant_audit(enterprise, caplog):
    """提交和拒绝均记录操作者及目标，禁止输出原始令牌。"""
    import logging
    e = enterprise
    caplog.set_level(logging.INFO, logger="reportweave.application.authorization.access_policy")
    assert e.access.inspect_user(e.admin, e.user).knowledge_base_ids == {e.library}
    with pytest.raises(AccessDenied):
        e.access.inspect_user(e.token, e.user)
    e.access.grants.set_grant(e.admin, e.user, e.library, enabled=False)
    with pytest.raises(AccessDenied):
        e.access.grants.set_grant(e.token, e.user, e.library, enabled=True)
    assert "管理成功" in caplog.text and "管理失败" in caplog.text
    assert str(e.user) in caplog.text and str(e.library) in caplog.text
    assert e.token not in caplog.text and e.admin not in caplog.text
    assert not e.access.inspect_user(e.admin, e.user).document_version_ids
