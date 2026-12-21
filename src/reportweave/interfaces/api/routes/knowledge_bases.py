from uuid import UUID

from fastapi import APIRouter, Query

from reportweave.domain.access import Permission
from reportweave.infrastructure.database.repositories.knowledge_bases import KnowledgeBaseRepository
from ..dependencies import Services, Token
from ..schemas.knowledge_bases import Library, LibraryOption, LibraryDetail

router = APIRouter(prefix="/knowledge-bases", tags=["知识库"])


@router.get("")
def accessible(services: Services, token: Token):
    """员工个人获授权的知识库。"""
    return services.kb.list_accessible(token)


@router.get("/management", response_model=list[LibraryOption])
def management(services: Services, token: Token, offset: int = Query(0, ge=0),
               limit: int = Query(20, ge=1, le=100)):
    """资料管理员与授权管理员只能获取管理所需的库标识和名称。"""
    from reportweave.infrastructure.database.repositories.role_assignments import RoleAssignmentRepository
    from reportweave.domain.access import AccessDenied

    with services.db.sessions() as s:
        actor = services.auth.authenticate_in(s, token)
        if not RoleAssignmentRepository(s).permissions(actor.user_id) & {Permission.DOCUMENT, Permission.GRANT}:
            raise AccessDenied()
        rows = KnowledgeBaseRepository(s).list_knowledge_bases(offset, limit)
        return [{"id": r.id, "name": r.name} for r in rows]


@router.post("", status_code=201)
def create(body: Library, services: Services, token: Token):
    """创建企业知识库。"""
    return services.kb.create(token, body.name, body.description)


@router.patch("/{key}", status_code=204)
def update(key: UUID, body: Library, services: Services, token: Token):
    """更新知识库元数据。"""
    services.kb.update(token, key, body.name, body.description)


@router.post("/{key}/archive", status_code=204)
def archive(key: UUID, services: Services, token: Token):
    """归档后撤出可检索范围。"""
    services.kb.archive(token, key)


@router.put("/{key}/documents/{version_id}", status_code=204)
def add(key: UUID, version_id: str, services: Services, token: Token):
    """加入已登记年报版本。"""
    services.kb.add_document(token, key, version_id)


@router.delete("/{key}/documents/{version_id}", status_code=204)
def remove(key: UUID, version_id: str, services: Services, token: Token):
    """只解除本库关联。"""
    services.kb.remove_document(token, key, version_id)


@router.get("/catalog", response_model=list[LibraryDetail])
def catalog(services: Services, token: Token, offset: int = Query(0, ge=0),
            limit: int = Query(20, ge=1, le=100)):
    """管理完整目录，归档库仍可核对资料归属。"""
    return services.kb.management_page(token, offset, limit)


@router.get("/{key}/documents")
def bindings(key: UUID, services: Services, token: Token, offset: int = Query(0, ge=0),
             limit: int = Query(20, ge=1, le=100)) -> list[str]:
    """按版本 ID 分页列出已关联年报。"""
    return services.kb.bindings(token, key, offset, limit)
