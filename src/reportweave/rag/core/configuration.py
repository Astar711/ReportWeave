"""仅开放算法参数，模型、凭证和服务器路径不进入客户端配置。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from reportweave.infrastructure.settings import ChunkSettings


class Slicing(ChunkSettings):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    vector_index: Literal["hnsw", "exact"] = "hnsw"
    parser: str = Field(default="pymupdf", pattern=r"^[a-z][a-z0-9_]{0,31}$")
    strip_headers: bool = True
    normalize_tables: bool = True
    link_tables: bool = True
    docling_ocr: bool = False
    detect_tables: bool = True
    clean: bool = True
    max_chars: int = Field(500, ge=64, le=4096)
    overlap: int = Field(40, ge=0, le=512)
    rows_per_chunk: int = Field(8, ge=1, le=100)
    data_token_budget: int = Field(256, ge=32, le=4096)

    @model_validator(mode="after")
    def compatible(self):
        if self.max_chars - self.overlap < 32:
            raise ValueError("每块至少应保留 32 个新字符")
        if self.include_section_path and self.text_strategy != "section":
            raise ValueError("仅章节切分支持章节路径")
        return self


class Retrieval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    mode: Literal["hybrid","bm25","dense"] = "hybrid"
    aliases: bool = True
    recall_limit: int = Field(30,ge=1,le=200)
    rrf_k: int = Field(60,ge=1,le=1000)
    fusion_limit: int = Field(20,ge=1,le=100)
    rerank: bool = True
    rerank_batch_size: int = Field(4,ge=1,le=8)
    rerank_max_length: int = Field(512,ge=8,le=512)
    expand_neighbors: bool = True
    result_limit: int = Field(5,ge=1,le=20)

    @model_validator(mode="after")
    def limits(self):
        if not self.result_limit <= self.fusion_limit <= self.recall_limit * (2 if self.mode=="hybrid" else 1):
            raise ValueError("返回数、融合数与召回数量不兼容")
        return self
