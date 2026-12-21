from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from reportweave.domain.access import AccessDenied, Permission, Role
from ..models import UserModel
from ..models.access import RolePermissionModel as RP, UserRoleModel as UR


class RoleAssignmentRepository:
    """角色与功能权限的集合查询和幂等写入。"""

    def __init__(self, session: Session):
        """同一事务内复用操作者、授权目标与变更。"""
        self.session = session

    def serialize_changes(self) -> None:
        """低频管理操作共用事务级锁，跨进程保护最后一名管理员。"""
        self.session.execute(select(func.pg_advisory_xact_lock(730031)))

    def roles(self, user_id: UUID) -> frozenset[Role]:
        """返回员工承担的全部内置角色。"""
        return frozenset(map(Role, self.session.scalars(select(UR.role_code).filter_by(user_id=user_id))))

    def members(self, role: Role, *, active_only: bool = False) -> frozenset[UUID]:
        """初始化检查全部成员，最后管理员检查仅统计启用账户。"""
        query = select(UR.user_id).where(UR.role_code == role)
        if active_only:
            query = query.join(UserModel).where(UserModel.status == "active")
        return frozenset(self.session.scalars(query))

    def protect_admin(self, user_id: UUID) -> None:
        """必须已取得管理锁，防止两次并发变更均看到另一名管理员。"""
        if self.members(Role.SYSTEM_ADMIN, active_only=True) == {user_id}:
            raise AccessDenied("不能移除最后一名启用的系统管理员")

    def permissions(self, user_id: UUID) -> frozenset[Permission]:
        """合并不同角色的功能权限。"""
        query = select(RP.permission_code).join(UR, UR.role_code == RP.role_code).where(UR.user_id == user_id)
        return frozenset(map(Permission, self.session.scalars(query)))

    def set_role(self, user_id: UUID, role: Role, enabled: bool) -> None:
        """重复分配或撤销不产生额外记录。"""
        key = dict(user_id=user_id, role_code=role)
        if enabled:
            self.session.execute(insert(UR).values(**key).on_conflict_do_nothing())
        else:
            self.session.execute(delete(UR).filter_by(**key))
