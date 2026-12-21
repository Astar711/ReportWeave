import logging
from uuid import UUID

from reportweave.domain.access import AccessDenied, Permission, Role
from reportweave.infrastructure.database.repositories.role_assignments import RoleAssignmentRepository
from reportweave.infrastructure.database.repositories.users import UserRepository

log = logging.getLogger(__name__)


class RoleManagement:
    """管理员初始化和员工角色分配。"""

    def __init__(self, policy):
        """使用统一管理事务。"""
        self.policy = policy

    def bootstrap_admin(self, user_id: UUID) -> None:
        """仅限可信本机，以已创建的启用账户一次性初始化管理员。"""
        try:
            with self.policy.db.sessions.begin() as session:
                repo = RoleAssignmentRepository(session)
                repo.serialize_changes()
                user = UserRepository(session).lock(user_id)
                if repo.members(Role.SYSTEM_ADMIN) or not user or user.status != "active":
                    raise AccessDenied("无法初始化管理员")
                repo.set_role(user_id, Role.SYSTEM_ADMIN, True)
        except Exception:
            log.warning("本机初始化管理员失败 target=%s", user_id)
            raise
        log.info("本机初始化管理员成功 target=%s", user_id)

    def set_role(self, token: str, user_id: UUID, role: Role, *, enabled: bool) -> None:
        """允许兼任多个角色，禁止自我提权及移除最后一名管理员。"""
        role = Role(role)
        with self.policy.management(token, Permission.ASSIGN, user_id, f"role:{role}:{enabled}") as (s, actor):
            repo = RoleAssignmentRepository(s)
            if not UserRepository(s).lock(user_id) or (actor == user_id and enabled):
                raise AccessDenied("无效授权目标")
            if not enabled and role == Role.SYSTEM_ADMIN:
                repo.protect_admin(user_id)
            repo.set_role(user_id, role, enabled)
