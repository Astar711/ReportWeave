"""记录已发布索引的输入、策略与存储位置。"""

from pathlib import Path
from typing import Annotated, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    JsonValue,
    NonNegativeInt,
    StringConstraints,
    model_validator,
)


NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class IndexInput(BaseModel):
    """记录本次实际使用的切分产物及纳入索引的块数。"""

    document_version_id: NonEmptyText
    chunk_artifact_path: Path
    chunk_artifact_sha256: Sha256
    chunk_count: NonNegativeInt


class IndexStrategy(BaseModel):
    """保存可复现的策略配置，例如分词词典版本或编码模型版本。"""

    key: NonEmptyText
    parameters: dict[str, JsonValue] = Field(default_factory=dict)


class IndexArtifact(BaseModel):
    """描述一路索引的构建策略、存储后端和已写入的记录数。"""

    strategy: IndexStrategy
    backend: IndexStrategy
    # 例如 SQLite 文件路径或 Qdrant 集合名。
    location: NonEmptyText
    record_count: NonNegativeInt


class IndexManifest(BaseModel):
    """描述同一版本的关键词、向量与可选财务事实产物。"""

    index_version_id: NonEmptyText
    built_at: AwareDatetime
    inputs: tuple[IndexInput, ...] = Field(min_length=1)
    lexical: IndexArtifact
    vector: IndexArtifact
    # 财务事实按年度列计数，不能加入块数相等的双路约束。
    facts: IndexArtifact | None = None

    @model_validator(mode="after")
    def validate_coverage_counts(self) -> Self:
        """校验两路记录数均与输入一致，具体块 ID 由构建服务核对。"""
        expected_count = sum(item.chunk_count for item in self.inputs)
        if self.lexical.record_count != expected_count or self.vector.record_count != expected_count:
            raise ValueError("关键词与向量索引的记录数均须等于纳入索引的块数")
        return self
