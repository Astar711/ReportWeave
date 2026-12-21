"""在 Qdrant 中保存证据向量并执行带范围过滤的检索。"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import isfinite
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse


@dataclass(frozen=True)
class VectorRecord:
    """已编码的证据块及其过滤字段。"""

    chunk_id: str
    vector: tuple[float, ...]
    stock_code: str
    report_year: int
    document_version_id: str
    usage: Literal["evidence", "reference_only"]


@dataclass(frozen=True)
class VectorFilters:
    """限制搜索的公司、报告年度、版本和证据用途。"""

    stock_code: str | None = None
    report_year: int | None = None
    document_version_id: str | None = None
    usage: Literal["evidence", "reference_only"] | None = None


@dataclass(frozen=True)
class VectorHit:
    """向量命中结果，余弦相似度越高越靠前。"""

    chunk_id: str
    score: float


class VectorStore:
    """管理单个索引版本对应的 Qdrant 集合。"""

    def __init__(self, client: QdrantClient, collection_name: str, *, dimension: int) -> None:
        """接收调用方管理的 Qdrant 客户端和集合配置。"""
        if not collection_name.strip() or dimension < 1:
            raise ValueError("集合名不能为空且向量维度必须大于 0")
        self._client = client
        self.collection_name = collection_name
        self.dimension = dimension

    def initialize(self) -> None:
        """创建余弦索引集合，或校验已存在集合的向量配置。"""
        if not self._client.collection_exists(self.collection_name):
            try:
                self._client.create_collection(
                    self.collection_name,
                    vectors_config=models.VectorParams(size=self.dimension, distance=models.Distance.COSINE),
                )
            except UnexpectedResponse as error:
                # 另一个进程可能在检查之后先创建了集合。
                if error.status_code != 409:
                    raise
        self.validate_collection()

    def validate_collection(self) -> None:
        """只读校验已有集合的向量配置。"""
        vectors = self._client.get_collection(self.collection_name).config.params.vectors
        if (
            not isinstance(vectors, models.VectorParams)
            or vectors.size != self.dimension
            or vectors.distance != models.Distance.COSINE
        ):
            raise ValueError(f"集合 {self.collection_name} 需要单个 {self.dimension} 维余弦向量")

    def write_batch(self, records: Iterable[VectorRecord]) -> None:
        """校验整批向量后写入，重试时同一块会更新原记录。"""
        points = []
        for record in records:
            if not record.chunk_id.strip() or not record.document_version_id.strip():
                raise ValueError("证据块 ID 和归档版本 ID 不能为空")
            if (
                len(record.stock_code) != 6
                or not record.stock_code.isascii()
                or not record.stock_code.isdecimal()
                or not 1000 <= record.report_year <= 9999
                or record.usage not in {"evidence", "reference_only"}
            ):
                raise ValueError(f"证据块 {record.chunk_id} 的过滤字段无效")
            # Qdrant 的点 ID 支持 UUID，原始业务 ID 保留在元数据中。
            points.append(
                models.PointStruct(
                    id=str(uuid5(NAMESPACE_URL, f"reportweave:chunk:{record.chunk_id}")),
                    vector=self._validate_vector(record.vector),
                    payload={
                        "chunk_id": record.chunk_id,
                        "stock_code": record.stock_code,
                        "report_year": record.report_year,
                        "document_version_id": record.document_version_id,
                        "usage": record.usage,
                    },
                )
            )
        if points:
            self._client.upsert(self.collection_name, points=points, wait=True)

    def search(
        self,
        query_vector: Sequence[float],
        *,
        filters: VectorFilters | None = None,
        limit: int = 10,
    ) -> tuple[VectorHit, ...]:
        """在指定范围内按余弦相似度取 Top-K。"""
        if limit < 1:
            raise ValueError("limit 必须大于 0")
        result = self._client.query_points(
            self.collection_name,
            query=self._validate_vector(query_vector),
            query_filter=self._scope_filter(filters),
            limit=limit,
            with_payload=["chunk_id"],
            with_vectors=False,
        )
        return tuple(VectorHit(self._read_chunk_id(point.payload), point.score) for point in result.points)

    def list_chunk_ids(self, *, filters: VectorFilters | None = None) -> tuple[str, ...]:
        """分页读取指定范围的证据块 ID。"""
        chunk_ids: list[str] = []
        offset = None
        scope = self._scope_filter(filters)
        while True:
            points, offset = self._client.scroll(
                self.collection_name, scroll_filter=scope, offset=offset, limit=256,
                with_payload=["chunk_id"], with_vectors=False,
            )
            chunk_ids.extend(self._read_chunk_id(point.payload) for point in points)
            if offset is None:
                return tuple(sorted(chunk_ids))

    def count_records(self) -> int:
        """返回集合的精确记录数。"""
        return self._client.count(self.collection_name, exact=True).count

    @staticmethod
    def _scope_filter(filters: VectorFilters | None) -> models.Filter | None:
        """让近邻搜索和巡检复用同一套元数据过滤。"""
        scope = filters or VectorFilters()
        conditions = [
            models.FieldCondition(key=key, match=models.MatchValue(value=value))
            for key, value in (
                ("stock_code", scope.stock_code),
                ("report_year", scope.report_year),
                ("document_version_id", scope.document_version_id),
                ("usage", scope.usage),
            )
            if value is not None
        ]
        return models.Filter(must=conditions) if conditions else None

    def _validate_vector(self, vector: Sequence[float]) -> list[float]:
        """校验写入和查询共用的向量约束。"""
        if len(vector) != self.dimension:
            raise ValueError(f"期望 {self.dimension} 维向量，实际为 {len(vector)} 维")
        values = list(vector)
        if not all(isfinite(value) for value in values) or not any(values):
            raise ValueError("向量须为有限值且不能全为零")
        return values

    @staticmethod
    def _read_chunk_id(payload: models.Payload | None) -> str:
        """从元数据恢复证据块 ID，及早暴露无效索引记录。"""
        chunk_id = (payload or {}).get("chunk_id")
        if not isinstance(chunk_id, str) or not chunk_id.strip():
            raise ValueError("Qdrant 向量记录缺少有效的 chunk_id")
        return chunk_id


def open_qdrant(url: str, **options) -> QdrantClient:
    """本机向量库直接连接，远程地址沿用客户端原有代理策略。"""
    from urllib.parse import urlsplit

    if urlsplit(url).hostname in {"127.0.0.1", "localhost", "::1"}:
        # 版本探测另行调用 httpx.get，不继承主连接的 trust_env。
        options.update(trust_env=False, check_compatibility=False)
    return QdrantClient(url=url, **options)
