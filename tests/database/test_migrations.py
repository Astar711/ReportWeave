from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from reportweave.infrastructure.database.repositories.users import UserRepository


def test_upgrade_legacy(db):
    """在隔离 schema 从 0001 升级旧用户，最终回滚整个测试 schema。"""
    with db.engine.connect() as conn:
        conn.exec_driver_sql("CREATE SCHEMA legacy_test")
        conn.exec_driver_sql("SET LOCAL search_path TO legacy_test")
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0001")
        conn.exec_driver_sql("INSERT INTO users(id, username, display_name, password_hash) "
                             "VALUES (gen_random_uuid(), 'legacy', 'legacy', 'hash')")
        assert not inspect(conn).has_table("auth_sessions")
        command.upgrade(cfg, "0002")
        assert not inspect(conn).has_table("user_roles")
        command.upgrade(cfg, "0003")
        assert not inspect(conn).has_table("conversation_turns")
        command.upgrade(cfg, "0004")
        assert not inspect(conn).has_table("chat_requests")
        command.upgrade(cfg, "head")
        assert "pending_question" in {column["name"] for column in inspect(conn).get_columns("chat_requests")}
        assert inspect(conn).has_table("chat_task_events")
        assert inspect(conn).has_table("chat_requests")
        assert inspect(conn).has_table("conversation_turns")
        assert inspect(conn).has_table("conversations")
        assert conn.exec_driver_sql("SELECT count(*) FROM user_roles").scalar_one() == 0
        assert conn.exec_driver_sql("SELECT count(*) FROM roles").scalar_one() == 3
        assert conn.exec_driver_sql("SELECT count(*) FROM role_permissions").scalar_one() == 9
        assert inspect(conn).has_table("auth_sessions")
        assert conn.exec_driver_sql("SELECT username FROM users").scalar_one() == "legacy"


def test_upgrade_again(db):
    """空库迁移后重连并重复升级，保留已提交数据且模型无漂移。"""
    with db.sessions.begin() as session:
        user = UserRepository(session).create("persist", "迁移", "test-hash")
    with db.engine.begin() as conn:
        assert {"users", "knowledge_bases", "knowledge_base_documents"} <= set(inspect(conn).get_table_names())
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        command.check(cfg)
    with db.sessions() as session:
        assert UserRepository(session).get_by_id(user.id) == user
