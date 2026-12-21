from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .settings import DatabaseSettings


class Database:
    """进程共享连接池，调用方用 with db.sessions.begin() 管理短事务。"""

    def __init__(self, settings: DatabaseSettings):
        """限制连接数，借出前检测断线，避免异常输出绑定参数。"""
        self.engine = create_engine(
            settings.url(), pool_size=settings.pool_size, max_overflow=0,
            pool_pre_ping=True, pool_timeout=settings.timeout, hide_parameters=True,
            connect_args={"connect_timeout": settings.timeout},
        )
        # 每次业务操作创建独立 Session，不跨线程共享。
        self.sessions = sessionmaker(self.engine)

    def close(self) -> None:
        """服务关闭后释放池中的空闲连接。"""
        self.engine.dispose()
