from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, SecretStr


class UserStatus(StrEnum):
    """禁用账户保留历史归属。"""

    ACTIVE = "active"
    DISABLED = "disabled"


class User(BaseModel):
    """离开数据库会话后仍可使用的只读业务快照。"""

    model_config = ConfigDict(from_attributes=True, frozen=True)
    id: UUID
    created_at: datetime
    updated_at: datetime
    username: str
    display_name: str
    status: UserStatus
    must_change_password: bool
    last_login_at: datetime | None


class Credentials(BaseModel):
    """认证专用视图，常规账户对象不携带哈希。"""

    model_config = ConfigDict(from_attributes=True, frozen=True)
    id: UUID
    status: UserStatus
    password_hash: SecretStr
