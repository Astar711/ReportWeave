"""在线检索内部契约。模型只能填写工具参数，不能指定索引路径或策略。"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from reportweave.domain.chunks import Chunk, NonEmptyText


class SearchRequest(BaseModel):
    """工具解析授权后交给检索服务的单报告请求。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    index_version_id: NonEmptyText  # 本次运行使用的索引版本。
    document_version_id: NonEmptyText  # 授权范围内唯一确定的年报版本。
    query: NonEmptyText = Field(max_length=512)
    limit: int = Field(strict=True, ge=1, le=20)  # 最终返回块数上限，包含扩展的邻块。


@dataclass(frozen=True)
class ProcessedQuery:
    """保留原问和两路输入，避免分词破坏稠密检索语义。"""

    original_query: str
    normalized_query: str
    lexical_tokens: tuple[str, ...]  # BM25 使用的分词结果。
    semantic_query: str  # 向量编码和精排共用的查询文本。


@dataclass(frozen=True)
class RetrievalHit:
    """引擎返回的原分与从 1 开始的名次。"""

    chunk_id: str
    channel: Literal["bm25", "dense"]
    score: float  # 各引擎的原始分数，分值方向可能不同。
    rank: int  # RRF 使用该渠道内的名次。


@dataclass(frozen=True)
class FusionCandidate:
    """保留两路来源，未命中的渠道没有名次。"""

    chunk_id: str
    bm25_rank: int | None
    dense_rank: int | None
    rrf_score: float


@dataclass(frozen=True)
class RankedCandidate:
    """跳过精排时不伪造模型分数。"""

    chunk: Chunk  # 按 ID 回取的完整原块，包含原文和出处。
    fusion: FusionCandidate  # 保留融合时的排名，便于追溯。
    rerank_score: float | None
