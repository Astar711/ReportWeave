from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from reportweave.infrastructure.database.repositories.knowledge_bases import KnowledgeBaseRepository
from reportweave.infrastructure.database.repositories.users import UserRepository


def test_membership(session):
    """验证空范围、跨库复用、独立移除、归档及写入保护。"""
    owner = UserRepository(session).create("owner", "管理员", "hash")
    repo = KnowledgeBaseRepository(session)
    a, b = [repo.create(name, owner.id).id for name in ("行业", "重点")]
    for key in (a, b):
        repo.add_document(key, "report-v1", owner.id)
    assert not repo.list_document_version_ids([])
    assert repo.list_document_version_ids([a, b]) == {"report-v1"}
    assert repo.remove_document(a, "report-v1")
    assert not repo.list_document_version_ids([a])
    assert repo.list_document_version_ids([b]) == {"report-v1"}
    repo.update(a, "改名", "说明")
    repo.archive(b)
    assert not repo.list_document_version_ids([a, b])
    assert repo.list_knowledge_bases() == [repo.get_by_id(a)]
    assert repo.get_by_id(a).name == "改名"
    with pytest.raises(LookupError):
        repo.add_document(b, "report-v2", owner.id)


def test_duplicate(session):
    """同库同版本不得重复关联。"""
    owner = UserRepository(session).create("owner", "管理员", "hash")
    repo = KnowledgeBaseRepository(session)
    key = repo.create("行业", owner.id).id
    repo.add_document(key, "v1", owner.id)
    with pytest.raises(IntegrityError):
        repo.add_document(key, "v1", owner.id)


def test_atomic(db):
    """无效创建者触发外键错误时，同一事务中的用户创建也要撤销。"""
    with pytest.raises(IntegrityError):
        with db.sessions.begin() as session:
            UserRepository(session).create("rollback", "员工", "hash")
            KnowledgeBaseRepository(session).create("失败", uuid4())
    with db.sessions() as session:
        assert UserRepository(session).get_by_username("rollback") is None
