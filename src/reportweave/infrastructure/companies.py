"""运行时与基准共用企业目录。是否可读仍由授权与发布清单决定。"""

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class Company(BaseModel):
    """保留证券代码前导零，行业用于后续分组。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str = Field(pattern=r"^[0-9]{6}$")
    name: str = Field(min_length=1)
    industry: str = Field(min_length=1)


def companies(path=Path("configs/companies.json")):
    """按代码读入，避免重名或重复代码造成歧义。"""
    rows = [Company.model_validate(r) for r in json.loads(path.read_bytes())]
    result = {r.code: r for r in rows}
    if not rows or len(result) != len(rows) or len({r.name for r in rows}) != len(rows):
        raise ValueError("企业目录为空或存在重复代码、简称")
    return result


def company_names():
    """返回工具与需求提取器使用的简称。"""
    return {k: v.name for k, v in companies().items()}
