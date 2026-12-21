"""校验离线阶段使用的 TOML 配置。"""

import tomllib
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field


class ParseSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    engine: Literal["pymupdf", "mineru", "docling"] = "pymupdf"
    docling_ocr: bool = False
    mineru_row_lookahead: int = Field(default=3, ge=0, le=30)


class ChunkSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text_strategy: Literal["section", "fixed"] = "section"
    table_strategy: Literal["rows", "whole", "tokens"] = "rows"
    max_chars: int = Field(default=500, ge=1)
    overlap: int = Field(default=0, ge=0)
    include_section_path: bool = False
    rows_per_chunk: int = Field(default=8, ge=1)
    data_token_budget: int = Field(default=256, ge=1)


class MinerUBatchSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window: int = Field(default=12, ge=1)
    mode: Literal["txt", "auto", "ocr"] = "txt"
    formula: bool = False


class IndexSettings(BaseModel):
    """索引输入、编码与本地存储的配置。"""

    model_config = ConfigDict(extra="forbid", validate_default=True)

    chunk_directory: Path = Path("artifacts/chunks")
    output_directory: Path = Path("artifacts/indexes")
    qdrant_url: AnyHttpUrl = "http://127.0.0.1:6333"
    user_dictionary: Path | None = None
    model_directory: Path | None = None
    device: str = Field(default="cuda", pattern=r"^(cpu|cuda(:[0-9]+)?)$")
    embedding_batch_size: int = Field(default=4, ge=1)
    max_length: int = Field(default=2048, ge=3, le=8192)
    write_batch_size: int = Field(default=64, ge=1)


class OnlineSettings(BaseModel):
    """检索策略仅由服务端配置，limit 只限制最终交付块数。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    reranker_directory: Path = Path("artifacts/models/bge-reranker-v2-m3")
    recall_limit: int = Field(default=30, ge=1, le=200)
    fusion_limit: int = Field(default=20, ge=1, le=100)
    rrf_k: int = Field(default=60, ge=1, le=1000)
    rerank_batch_size: int = Field(default=4, ge=1, le=32)
    rerank_max_length: int = Field(default=512, ge=8, le=8192)
    expand_neighbors: bool = True
    qdrant_timeout: int = Field(default=5, ge=1, le=60)


Settings = TypeVar("Settings", bound=BaseModel)


def load_settings(
    path: Path | None, section: str, model: type[Settings], overrides: dict,
) -> Settings:
    """加载默认文件或用户指定文件，让显式命令行参数覆盖对应项。"""
    default = Path("configs") / f"{section}.toml"
    settings = {}
    if path is not None or default.is_file():
        with (path or default).open("rb") as stream:
            settings = tomllib.load(stream).get(section)
        if not isinstance(settings, dict):
            raise ValueError(f"配置文件缺少 [{section}] 段")
    model.model_validate(settings)
    return model.model_validate({**settings, **{k: v for k, v in overrides.items() if v is not None}})
