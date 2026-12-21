from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, SecretStr


class AuthenticationError(Exception):
    """登录或凭证校验失败，不向调用端披露账户状态。"""


class PasswordChangeRequired(AuthenticationError):
    """临时密码只能用于改密和退出。"""


class AuthenticatedUser(BaseModel):
    """供业务层使用的可信身份。"""

    model_config = ConfigDict(frozen=True)
    user_id: UUID

    @property
    def caller_id(self) -> str:
        """与 TurnExecutor 的字符串身份契约保持一致。"""
        return str(self.user_id)


class LoginResult(BaseModel):
    """仅在签发时返回原始令牌，默认展示和序列化时隐藏。"""

    model_config = ConfigDict(frozen=True)
    token: SecretStr
    expires_at: datetime
    must_change_password: bool
