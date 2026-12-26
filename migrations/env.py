"""命令行使用项目配置，测试显式传入隔离连接。"""

import re
from alembic import context

from reportweave.infrastructure.database import models  # 注册三张表
from reportweave.infrastructure.database.base import Base
from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.settings import DatabaseSettings


def include_name(name, kind, parents):
    # 版本化索引由构建服务管理，不能被自动生成的业务迁移删除。
    return kind != "table" or not re.fullmatch(r"reportweave_[a-f0-9]{32}(_lex)?", name)


def migrate(connection=None):
    """线上迁移和离线 SQL 使用同一份 ORM 元数据。"""
    context.configure(connection=connection, dialect_name="postgresql",
                      target_metadata=Base.metadata, include_name=include_name, literal_binds=context.is_offline_mode())
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    migrate()
elif "connection" in context.config.attributes:
    migrate(context.config.attributes["connection"])
else:
    db = Database(DatabaseSettings.load())
    try:
        with db.engine.connect() as conn:
            migrate(conn)
    finally:
        db.close()
