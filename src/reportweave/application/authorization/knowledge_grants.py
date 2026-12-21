from uuid import UUID

from reportweave.domain.access import AccessDenied, Permission
from reportweave.infrastructure.database.repositories.knowledge_bases import KnowledgeBaseRepository
from reportweave.infrastructure.database.repositories.knowledge_grants import KnowledgeGrantRepository
from reportweave.infrastructure.database.repositories.users import UserRepository


class KnowledgeGrants:
    """知识库级别的读权限授予与撤销。"""

    def __init__(self, policy):
        """复用统一的管理员鉴权和审计。"""
        self.policy = policy

    def set_grant(self, token: str, user_id: UUID, kb_id: UUID, *, enabled: bool) -> None:
        """只向其他员工发放有效库的读权限，归档后仍可清理授权。"""
        with self.policy.management(token, Permission.GRANT, user_id, f"grant:{kb_id}:{enabled}") as (s, actor):
            kb = KnowledgeBaseRepository(s).get_by_id(kb_id)
            if not UserRepository(s).lock(user_id) or not kb:
                raise AccessDenied("无效授权目标")
            if enabled and (actor == user_id or kb.status != "active"):
                raise AccessDenied("不能授予该权限")
            KnowledgeGrantRepository(s).set_grant(user_id, kb_id, actor, enabled)
