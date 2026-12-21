from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr
from .base import Input, Reset


class Login(Input):
    """不自动去除密码空格。"""

    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=256)


class Change(Reset):
    """个人改密时还需验证旧密码。"""

    old_password: SecretStr = Field(min_length=1, max_length=256)


class LoginView(BaseModel):
    """登录结果不含会话凭据。"""

    expires_at: datetime
    must_change_password: bool


class IdentityView(BaseModel):
    """仅返回当前员工身份和服务端计算的有效权限。"""

    id: UUID
    username: str
    display_name: str
    permissions: list[str]
