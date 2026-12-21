from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from reportweave.domain.knowledge_bases import KnowledgeBase, KnowledgeBaseStatus
from ..models import KnowledgeBaseDocumentModel as Link
from ..models import KnowledgeBaseModel as KB


class KnowledgeBaseRepository:
    """维护知识库及文档归属，不操作 PDF 或检索索引。"""

    def __init__(self, session: Session):
        """与用户仓储共享调用方事务。"""
        self.session = session

    def create(self, name: str, created_by: UUID, description: str = "") -> KnowledgeBase:
        """记录企业知识库及创建人。"""
        row = KB(name=name, created_by=created_by, description=description)
        self.session.add(row)
        self.session.flush()
        return KnowledgeBase.model_validate(row)

    def get_by_id(self, kb_id: UUID) -> KnowledgeBase | None:
        """管理详情允许查看归档状态。"""
        row = self.session.get(KB, kb_id)
        return KnowledgeBase.model_validate(row) if row else None

    def list_knowledge_bases(self, offset: int = 0, limit: int = 50) -> list[KnowledgeBase]:
        """按名称分页，只列出有效库。"""
        query = select(KB).filter_by(status=KnowledgeBaseStatus.ACTIVE).order_by(KB.name)
        return [KnowledgeBase.model_validate(r) for r in self.session.scalars(query.offset(offset).limit(limit))]

    def list_by_ids(self, kb_ids: Iterable[UUID]) -> list[KnowledgeBase]:
        """在数据库内按授权集合过滤，避免先分页后过滤。"""
        query = select(KB).where(KB.id.in_(tuple(kb_ids)), KB.status == "active").order_by(KB.name)
        return [KnowledgeBase.model_validate(row) for row in self.session.scalars(query)]

    def require_active(self, kb_id: UUID) -> None:
        """关联变更前锁定并校验目标库。"""
        self._active(kb_id)

    def _active(self, kb_id: UUID) -> KB:
        """锁定目标库，避免检查通过后被并发归档。"""
        row = self.session.scalar(select(KB).filter_by(id=kb_id).with_for_update()
                                  .execution_options(populate_existing=True))
        if row is None or row.status != KnowledgeBaseStatus.ACTIVE:
            raise LookupError("知识库不存在或已归档")
        return row

    def update(self, kb_id: UUID, name: str, description: str) -> None:
        """更新有效知识库的名称和介绍。"""
        row = self._active(kb_id)
        row.name, row.description = name, description
        self.session.flush()

    def archive(self, kb_id: UUID) -> None:
        """归档后保留文档关系供追溯。"""
        self._active(kb_id).status = KnowledgeBaseStatus.ARCHIVED
        self.session.flush()

    def add_document(self, kb_id: UUID, version_id: str, added_by: UUID) -> None:
        """关联由上层核对过清单的文档版本。"""
        if not version_id.strip() or version_id != version_id.strip():
            raise ValueError("文档版本 ID 无效")
        self._active(kb_id)
        self.session.add(Link(knowledge_base_id=kb_id, document_version_id=version_id, added_by=added_by))
        self.session.flush()

    def ensure_document(self, kb_id: UUID, version_id: str, added_by: UUID) -> None:
        """HTTP PUT 重放时保留原有添加者与时间。"""
        self._active(kb_id)
        self.session.execute(insert(Link).values(
            knowledge_base_id=kb_id, document_version_id=version_id, added_by=added_by
        ).on_conflict_do_nothing())

    def remove_document(self, kb_id: UUID, version_id: str) -> bool:
        """仅删除指定库内的关联，重复移除返回 False。"""
        stmt = delete(Link).filter_by(knowledge_base_id=kb_id, document_version_id=version_id)
        return self.session.scalar(stmt.returning(Link.knowledge_base_id)) is not None

    def list_document_version_ids(self, kb_ids: Iterable[UUID]) -> frozenset[str]:
        """合并指定有效库的版本；调用方仍需与当前索引取交集。"""
        # 空集合也必须保留 IN 限制，防止无授权时返回全部资料。
        query = select(Link.document_version_id).join(KB).where(
            KB.id.in_(tuple(kb_ids)), KB.status == KnowledgeBaseStatus.ACTIVE
        ).distinct()
        return frozenset(self.session.scalars(query))

    def management_page(self, offset: int, limit: int) -> list[KnowledgeBase]:
        """管理目录包含归档库，以唯一键稳定分页。"""
        rows = select(KB).order_by(KB.name, KB.id).offset(offset).limit(limit)
        return [KnowledgeBase.model_validate(row) for row in self.session.scalars(rows)]

    def binding_page(self, key: UUID, offset: int, limit: int) -> list[str]:
        """单库关联清单保留归档关系，不返回原文。"""
        rows = select(Link.document_version_id).filter_by(knowledge_base_id=key)
        return list(self.session.scalars(rows.order_by(Link.document_version_id).offset(offset).limit(limit)))
