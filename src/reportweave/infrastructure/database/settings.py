import os
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import URL


class DatabaseSettings(BaseModel):
    """校验连接参数并隐藏密码。"""

    host: str = Field(default="127.0.0.1", min_length=1)
    port: int = Field(default=55432, ge=1, le=65535)
    name: str = Field(default="reportweave", min_length=1)
    user: str = Field(default="reportweave", min_length=1)
    password: SecretStr = Field(min_length=1)
    pool_size: int = Field(default=5, gt=0)
    timeout: int = Field(default=10, gt=0)

    @classmethod
    def load(cls, path: Path = Path(".env")) -> "DatabaseSettings":
        """进程环境优先于本地配置，仅提取数据库字段。"""
        env = {**dotenv_values(path, encoding="utf-8-sig"), **os.environ}
        return cls.model_validate({
            k: env[f"RW_DB_{k.upper()}"] for k in cls.model_fields if f"RW_DB_{k.upper()}" in env
        })

    def url(self) -> URL:
        """分字段传递密码，防止特殊字符影响 URL 解析。"""
        return URL.create("postgresql+psycopg", self.user, self.password.get_secret_value(),
                          self.host, self.port, self.name)
