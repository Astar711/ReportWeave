from pydantic import Field, SecretStr
from reportweave.domain.users import UserStatus
from .authentication import Login
from .base import Input, Reset


class NewUser(Login):
    """管理员创建员工，首次登录须改密。"""

    password: SecretStr = Field(min_length=6, max_length=256)
    display_name: str = Field(min_length=1, max_length=100)


class Status(Input):
    """员工启停状态。"""

    status: UserStatus
