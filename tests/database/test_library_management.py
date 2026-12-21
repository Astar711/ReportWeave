from uuid import uuid4

import pytest

from reportweave.domain.access import AccessDenied, Permission, Role


def test_effective_libraries(enterprise):
    """新增资料继承授权，移除一条路径不影响其他库，归档即失效。"""
    e = enterprise
    with pytest.raises(AccessDenied):
        e.kb.create(e.token, "x")
    assert [k.id for k in e.kb.list_accessible(e.token)] == [e.library]
    second = e.kb.create(e.operator, uuid4().hex).id
    e.kb.add_document(e.operator, second, "a")
    e.access.grants.set_grant(e.admin, e.user, second, enabled=True)
    e.kb.remove_document(e.operator, e.library, "a")
    e.kb.add_document(e.operator, second, "b")
    assert e.access.get_access_scope(e.token, Permission.CHAT).document_version_ids == {"a", "b"}
    e.kb.archive(e.operator, second)
    assert not e.access.get_access_scope(e.token, Permission.CHAT).document_version_ids
    with pytest.raises(AccessDenied):
        e.access.grants.set_grant(e.admin, e.user, second, enabled=True)


def test_no_self_extension(enterprise, root_admin):
    """兼任资料管理员不能向自己可读的库塞入越权版本。"""
    e = enterprise
    with pytest.raises(AccessDenied):
        e.access.grants.set_grant(e.admin, root_admin[0], e.library, enabled=True)
    e.access.roles.set_role(e.admin, e.user, Role.KNOWLEDGE_ADMIN, enabled=True)
    with pytest.raises(AccessDenied):
        e.kb.add_document(e.token, e.library, "b")
    with pytest.raises(ValueError):
        e.kb.add_document(e.operator, e.library, "unknown")
