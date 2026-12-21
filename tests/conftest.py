from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config

from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.settings import DatabaseSettings


@pytest.fixture(scope="session")
def db():
    """授权测试单独使用一个临时数据库，保留旧测试的行数假设。"""
    yield from _temporary_database()


@pytest.fixture(scope="session")
def access_db():
    """授权与并发用例会提交业务数据，与其他集成测试隔离。"""
    yield from _temporary_database()


def _temporary_database():
    """仅在显式启用时创建随机测试库，绝不向开发库写入测试数据。"""
    import os
    if os.getenv("RW_DB_TEST") != "1":
        pytest.skip("设置 RW_DB_TEST=1 运行 PostgreSQL 集成测试")
    settings = DatabaseSettings.load()
    admin = Database(settings)
    name = "rw_test_" + uuid4().hex
    test = Database(settings.model_copy(update={"name": name}))
    try:
        # PostgreSQL 的建库与删库指令不能放进普通事务。
        with admin.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(f"CREATE DATABASE {name}")
            try:
                with test.engine.begin() as target:
                    config = Config("alembic.ini")
                    config.attributes["connection"] = target
                    command.upgrade(config, "head")
                yield test
            finally:
                test.close()
                conn.exec_driver_sql(f"DROP DATABASE {name}")
    finally:
        admin.close()


@pytest.fixture(scope="session")
def employee_factory(access_db):
    """为授权测试签发独立登录，密码流程由认证专题单测覆盖。"""
    from datetime import timedelta
    from reportweave.infrastructure.database.repositories.auth_sessions import AuthSessionRepository
    from reportweave.infrastructure.database.repositories.users import UserRepository
    from reportweave.infrastructure.security.tokens import generate_token, hash_token

    def create():
        """直接建立已完成首次改密的测试员工。"""
        token = generate_token()
        with access_db.sessions.begin() as s:
            repo = UserRepository(s)
            user = repo.create(uuid4().hex, "员工", "test")
            repo.update_password_hash(user.id, "test", must_change=False)
            AuthSessionRepository(s).create(user.id, hash_token(token), timedelta(hours=1))
        return user.id, token
    return create


@pytest.fixture(scope="session")
def root_admin(access_db, employee_factory):
    """独立测试库一次性初始化首位管理员。"""
    from reportweave.application.authorization.access_policy import AccessPolicy
    admin = employee_factory()
    AccessPolicy(access_db).roles.bootstrap_admin(admin[0])
    return admin


@pytest.fixture
def enterprise(access_db, root_admin, employee_factory):
    """真实授权关系配合两份模拟归档，测试不依赖模型或生产索引。"""
    from types import SimpleNamespace
    from unittest.mock import Mock
    from reportweave.application.authorization.access_policy import AccessPolicy
    from reportweave.application.knowledge.library_management import LibraryManagement
    from reportweave.domain.access import Role
    from reportweave.domain.documents import ReportType
    from reportweave.domain.indexes import IndexManifest

    access = AccessPolicy(access_db)
    admin = root_admin[1]
    docs = Mock()
    versions = {key: SimpleNamespace(version_id=key, identity=SimpleNamespace(
        report_type=ReportType.ANNUAL_REPORT_FULL, stock_code=code, report_year=2024))
        for key, code in (("a", "000858"), ("b", "600519"))}
    docs.get_version.side_effect = versions.get
    kb = LibraryManagement(access, docs)
    manager, operator = employee_factory()
    access.roles.set_role(admin, manager, Role.KNOWLEDGE_ADMIN, enabled=True)
    user, token = employee_factory()
    access.roles.set_role(admin, user, Role.EMPLOYEE, enabled=True)
    library = kb.create(operator, uuid4().hex).id
    kb.add_document(operator, library, "a")
    access.grants.set_grant(admin, user, library, enabled=True)
    artifact = dict(strategy={"key": "s"}, backend={"key": "b"}, location="test", record_count=2)
    manifest = IndexManifest(index_version_id="idx", built_at="2026-01-01T00:00:00Z",
                             inputs=[dict(document_version_id=d, chunk_artifact_path="c", chunk_count=1,
                                          chunk_artifact_sha256="a" * 64) for d in versions],
                             lexical=artifact, vector=artifact)
    return SimpleNamespace(access=access, admin=admin, docs=docs, versions=versions, kb=kb,
                           operator=operator, user=user, token=token, library=library, manifest=manifest)
