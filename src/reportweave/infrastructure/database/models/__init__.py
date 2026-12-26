"""导入全部映射，确保迁移时元数据完整。"""

from . import conversations, pipelines
from .jobs import JobRecord, JobProgress
from . import access  # 注册权限关联表
from .users import UserModel
from .knowledge_bases import KnowledgeBaseModel, KnowledgeBaseDocumentModel

from .auth_sessions import AuthSessionModel

__all__ = ["JobRecord", "JobProgress", "UserModel", "KnowledgeBaseModel", "KnowledgeBaseDocumentModel", "AuthSessionModel"]
