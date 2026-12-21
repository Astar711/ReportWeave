from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from reportweave.domain.users import Credentials, User, UserStatus
from ..models import UserModel


class UserRepository:
    """员工持久化，凭据查询与公开账户查询分开。"""

    def __init__(self, session: Session):
        """使用调用方的事务。"""
        self.session = session

    def lock(self, user_id: UUID) -> UserModel | None:
        """先锁账户再操作登录会话，刷新可能已过期的 ORM 快照。"""
        return self.session.scalar(
            select(UserModel).filter_by(id=user_id).with_for_update()
            .execution_options(populate_existing=True)
        )

    def create(self, username: str, display_name: str, password_hash: str) -> User:
        """保存由认证层生成的哈希，返回不含凭据的快照。"""
        row = UserModel(username=username, display_name=display_name, password_hash=password_hash)
        self.session.add(row)
        self.session.flush()  # 取得默认值和主键，保留整体回滚能力。
        return User.model_validate(row)

    def get_by_id(self, user_id: UUID) -> User | None:
        """按稳定身份查询，包括已禁用账户。"""
        row = self.session.get(UserModel, user_id)
        return User.model_validate(row) if row else None

    def get_by_username(self, username: str) -> User | None:
        """按唯一登录名精确查找。"""
        row = self.session.scalar(select(UserModel).filter_by(username=username))
        return User.model_validate(row) if row else None

    def get_credentials(self, username: str) -> Credentials | None:
        """只为密码验证读取认证字段。"""
        row = self.session.scalar(select(UserModel).filter_by(username=username))
        return Credentials.model_validate(row) if row else None

    def list_users(self, offset: int = 0, limit: int = 50) -> list[User]:
        """按唯一用户名稳定分页。"""
        query = select(UserModel).order_by(UserModel.username).offset(offset).limit(limit)
        return [User.model_validate(row) for row in self.session.scalars(query)]

    def _update(self, user_id: UUID, **values: object) -> None:
        """不存在的账户显式报错，避免把空更新当成成功。"""
        stmt = update(UserModel).where(UserModel.id == user_id).values(**values)
        if self.session.scalar(stmt.returning(UserModel.id)) is None:
            raise LookupError("用户不存在")

    def update_status(self, user_id: UUID, status: UserStatus) -> None:
        """启用或禁用账户，保留历史归属。"""
        self._update(user_id, status=status.value)

    def update_password_hash(self, user_id: UUID, password_hash: str, *, must_change: bool) -> None:
        """同步更新哈希和首次改密标志。"""
        self._update(user_id, password_hash=password_hash, must_change_password=must_change)

    def update_last_login(self, user_id: UUID) -> None:
        """认证成功后使用数据库时间记录登录。"""
        self._update(user_id, last_login_at=func.now())
