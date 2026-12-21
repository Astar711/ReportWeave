import logging
from contextlib import contextmanager
from uuid import UUID

from reportweave.application.authorization.access_policy import AccessPolicy
from reportweave.domain.access import Permission, AccessDenied
from reportweave.infrastructure.database.repositories.role_assignments import RoleAssignmentRepository

from sqlalchemy.exc import IntegrityError

from reportweave.domain.users import User, UserStatus
from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.repositories.auth_sessions import AuthSessionRepository
from reportweave.infrastructure.database.repositories.users import UserRepository
from reportweave.infrastructure.security.passwords import hash_password


log = logging.getLogger(__name__)


class UserManagement:
    """仅供可信管理入口使用，网络管理入口需另行校验角色。"""

    def __init__(self, db: Database):
        """共享连接池，各操作独立提交。"""
        self.db = db

    @contextmanager
    def _operation(self, target, action):
        """本机运维入口；与在线管理共用最后管理员保护锁。"""
        try:
            with self.db.sessions.begin() as session:
                RoleAssignmentRepository(session).serialize_changes()
                yield session
        except Exception:
            log.warning("本机管理失败 action=%s target=%r", action, target)
            raise
        log.info("本机管理成功 action=%s target=%r", action, target)

    def create_user(self, username: str, display_name: str, password: str) -> User:
        """创建必须改密的员工，数据库唯一约束处理并发重名。"""
        if not username.strip() or username != username.strip() or len(username) > 64:
            raise ValueError("用户名须为 1 至 64 个字符且首尾无空白")
        if not display_name.strip() or len(display_name) > 100:
            raise ValueError("显示名须为 1 至 100 个字符")
        encoded = hash_password(password)
        try:
            with self._operation(username, "create") as session:
                return UserRepository(session).create(username, display_name, encoded)
        except IntegrityError as exc:
            if exc.orig.diag.constraint_name == "uq_users_username":
                raise ValueError("用户名已存在") from None
            raise

    def disable_user(self, user_id: UUID) -> None:
        """禁用与全端退出原子提交。"""
        self._change(user_id, status=UserStatus.DISABLED)

    def enable_user(self, user_id: UUID) -> None:
        """恢复账户，不恢复已撤销的凭证。"""
        self._change(user_id, status=UserStatus.ACTIVE)

    def reset_password(self, user_id: UUID, password: str) -> None:
        """管理员重置临时密码，保留原有启停状态。"""
        self._change(user_id, encoded=hash_password(password))

    def _change(self, user_id: UUID, *, status: UserStatus | None = None, encoded: str | None = None) -> None:
        """与登录使用一致的加锁顺序，避免漏撤销刚签发的会话。"""
        with self._operation(user_id, status or "reset") as session:
            if status == UserStatus.DISABLED:
                RoleAssignmentRepository(session).protect_admin(user_id)
            users = UserRepository(session)
            if users.lock(user_id) is None:
                raise LookupError("账户不存在")
            if status is not None:
                users.update_status(user_id, status)
            if encoded is not None:
                users.update_password_hash(user_id, encoded, must_change=True)
            if status == UserStatus.DISABLED or encoded is not None:
                AuthSessionRepository(session).revoke_all(user_id)


class EmployeeManagement(UserManagement):
    """请求级在线账户管理，必须提供当前登录；不复用本机免鉴权入口。"""

    def __init__(self, db: Database, token: str):
        """仅在当前请求使用，不写入共享服务。"""
        super().__init__(db)
        self._token = token

    @contextmanager
    def _operation(self, target, action):
        """禁止用管理员重置路径替代个人改密。"""
        with AccessPolicy(self.db).management(self._token, Permission.USER, target, action) as (s, actor):
            if target == actor and action == "reset":
                raise AccessDenied("请通过个人改密流程操作")
            yield s
