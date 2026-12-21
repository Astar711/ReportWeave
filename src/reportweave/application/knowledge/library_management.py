"""资料管理与阅读授权独立，版本来源只接受归档登记。"""

from uuid import UUID

from reportweave.domain.access import AccessDenied, Permission
from reportweave.domain.documents import ReportType
from reportweave.infrastructure.database.repositories.knowledge_grants import KnowledgeGrantRepository
from reportweave.infrastructure.database.repositories.knowledge_bases import KnowledgeBaseRepository
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.application.authorization.access_policy import AccessPolicy


class LibraryManagement:
    """服务端管理资料归属，文档索引不随归属变更而复制。"""

    def __init__(self, access: AccessPolicy, documents: DocumentStore):
        """复用授权服务和归档登记库。"""
        self.access = access
        self.documents = documents

    def create(self, token: str, name: str, description: str = ""):
        """创建企业知识库，不给创建人自动授权。"""
        with self.access.management(token, Permission.CREATE, name, "create") as (s, actor):
            return KnowledgeBaseRepository(s).create(name, actor, description)

    def update(self, token: str, kb_id: UUID, name: str, description: str):
        """更新名称和说明。"""
        with self.access.management(token, Permission.UPDATE, kb_id, "update") as (s, _):
            KnowledgeBaseRepository(s).update(kb_id, name, description)

    def archive(self, token: str, kb_id: UUID):
        """归档同时让该库的读取路径失效。"""
        with self.access.management(token, Permission.ARCHIVE, kb_id, "archive") as (s, _):
            KnowledgeBaseRepository(s).archive(kb_id)

    def add_document(self, token: str, kb_id: UUID, version_id: str):
        """只能向自己可读的库加入已有阅读权的版本，防止变相自授权。"""
        with self.access.management(token, Permission.DOCUMENT, (kb_id, version_id), "add") as (s, actor):
            repo = KnowledgeBaseRepository(s)
            granted = KnowledgeGrantRepository(s).libraries(actor)
            if kb_id in granted and version_id not in repo.list_document_version_ids(granted):
                raise AccessDenied("不能通过资料归属扩大自己的范围")
            version = self.documents.get_version(version_id)
            if (not version or version.version_id != version_id
                    or version.identity.report_type != ReportType.ANNUAL_REPORT_FULL):
                raise ValueError("无有效的已登记年报全文")
            repo.ensure_document(kb_id, version_id, actor)

    def remove_document(self, token: str, kb_id: UUID, version_id: str) -> bool:
        """只移除当前有效库的关联。"""
        with self.access.management(token, Permission.DOCUMENT, (kb_id, version_id), "remove") as (s, _):
            repo = KnowledgeBaseRepository(s)
            repo.require_active(kb_id)
            return repo.remove_document(kb_id, version_id)

    def list_accessible(self, token: str):
        """只列出本人获准阅读的有效库。"""
        with self.access.db.sessions.begin() as session:
            actor = self.access.require_permission(session, token, Permission.READ)
            return KnowledgeBaseRepository(session).list_by_ids(KnowledgeGrantRepository(session).libraries(actor))

    def management_page(self, token: str, offset: int, limit: int):
        """仅资料管理员可查看包含归档状态与描述的目录。"""
        with self.access.db.sessions.begin() as session:
            self.access.require_permission(session, token, Permission.DOCUMENT)
            return KnowledgeBaseRepository(session).management_page(offset, limit)

    def bindings(self, token: str, key: UUID, offset: int, limit: int):
        """资料归属管理不授予原页读取权。"""
        with self.access.db.sessions.begin() as session:
            self.access.require_permission(session, token, Permission.DOCUMENT)
            repo = KnowledgeBaseRepository(session)
            if repo.get_by_id(key) is None:
                raise LookupError("知识库不存在")
            return repo.binding_page(key, offset, limit)
