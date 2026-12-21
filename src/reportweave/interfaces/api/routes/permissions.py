from uuid import UUID

from fastapi import APIRouter

from reportweave.domain.access import Role, AccessScope
from ..dependencies import Services, Token

router = APIRouter(prefix="/admin/users", tags=["员工与授权"])


@router.get("/{user_id}/access", response_model=AccessScope)
def inspect(user_id: UUID, services: Services, token: Token):
    """管理员查看权限关系不获得原文内容。"""
    return services.access.inspect_user(token, user_id)


@router.put("/{user_id}/roles/{role}", status_code=204)
def assign(user_id: UUID, role: Role, services: Services, token: Token):
    """分配内置角色。"""
    services.access.roles.set_role(token, user_id, role, enabled=True)


@router.delete("/{user_id}/roles/{role}", status_code=204)
def unassign(user_id: UUID, role: Role, services: Services, token: Token):
    """撤销角色。"""
    services.access.roles.set_role(token, user_id, role, enabled=False)


@router.put("/{user_id}/grants/{kb_id}", status_code=204)
def grant(user_id: UUID, kb_id: UUID, services: Services, token: Token):
    """授予知识库读取权。"""
    services.access.grants.set_grant(token, user_id, kb_id, enabled=True)


@router.delete("/{user_id}/grants/{kb_id}", status_code=204)
def revoke(user_id: UUID, kb_id: UUID, services: Services, token: Token):
    """撤销知识库读取权。"""
    services.access.grants.set_grant(token, user_id, kb_id, enabled=False)
