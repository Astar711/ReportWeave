from uuid import UUID

from fastapi import APIRouter, Query

from reportweave.application.identity.user_management import EmployeeManagement
from reportweave.domain.access import Permission
from reportweave.domain.users import UserStatus, User
from reportweave.infrastructure.database.repositories.users import UserRepository
from ..dependencies import Services, Token
from ..schemas.employees import NewUser, Reset, Status

router = APIRouter(prefix="/admin/users", tags=["员工与授权"])


@router.get("", response_model=list[User])
def users(services: Services, token: Token, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    """分页查看不含密码哈希的员工快照。"""
    with services.db.sessions() as s:
        services.access.require_permission(s, token, Permission.USER)
        return UserRepository(s).list_users(offset, limit)


@router.post("", status_code=201)
def create(body: NewUser, services: Services, token: Token):
    """认证先于昂贵哈希，写入事务内再次校验管理员。"""
    with services.db.sessions() as s:
        services.access.require_permission(s, token, Permission.USER)
    return EmployeeManagement(services.db, token).create_user(
        body.username, body.display_name, body.password.get_secret_value())


@router.patch("/{user_id}/status", status_code=204)
def status(user_id: UUID, body: Status, services: Services, token: Token):
    """保留最后管理员保护和全端撤销。"""
    manager = EmployeeManagement(services.db, token)
    if body.status == UserStatus.ACTIVE:
        manager.enable_user(user_id)
    else:
        manager.disable_user(user_id)


@router.post("/{user_id}/reset-password", status_code=204)
def reset(user_id: UUID, body: Reset, services: Services, token: Token):
    """重置后要求员工首次改密。"""
    with services.db.sessions() as s:
        services.access.require_permission(s, token, Permission.USER)
    EmployeeManagement(services.db, token).reset_password(user_id, body.password.get_secret_value())
