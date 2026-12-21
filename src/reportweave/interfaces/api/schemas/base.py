from pydantic import BaseModel, ConfigDict, Field, SecretStr


class Input(BaseModel):
    """所有写入拒绝用户自行添加身份、权限或路径。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Reset(Input):
    """临时密码。"""

    password: SecretStr = Field(min_length=6, max_length=256)
