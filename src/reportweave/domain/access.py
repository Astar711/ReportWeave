"""单企业固定角色，功能权限与资料读取范围独立。"""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class Role(StrEnum):
    """角色可叠加，授权关系由数据库维护。"""

    EMPLOYEE = "employee"
    KNOWLEDGE_ADMIN = "knowledge_admin"
    SYSTEM_ADMIN = "system_admin"


class Permission(StrEnum):
    """应用层各受控操作的稳定标识。"""

    CHAT = "chat:ask"
    READ = "report:read"
    CREATE = "knowledge:create"
    UPDATE = "knowledge:update"
    ARCHIVE = "knowledge:archive"
    DOCUMENT = "document:manage"
    USER = "user:manage"
    ASSIGN = "role:assign"
    GRANT = "access:grant"


class AccessDenied(PermissionError):
    """拒绝操作时不透露范围外的资料信息。"""


@dataclass(frozen=True)
class AccessScope:
    """一次短事务产生的授权快照，不携带登录凭证。"""

    user_id: UUID
    roles: frozenset[Role]
    permissions: frozenset[Permission]
    knowledge_base_ids: frozenset[UUID]
    document_version_ids: frozenset[str]
