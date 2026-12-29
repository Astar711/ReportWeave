"""按发布清单回取原块。文件路径来自受信配置与清单，模型只提供搜索词。"""

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from reportweave.domain.chunks import Chunk
from reportweave.domain.indexes import IndexManifest
from reportweave.rag.offline.chunking.chunk_builder import ChunkArtifact
from reportweave.rag.offline.indexing.facts import row_parents


@dataclass(frozen=True)
class DocumentChunks:
    """切分器按阅读顺序写入的原块及其位置映射。"""

    chunks: tuple[Chunk, ...]
    positions: dict[str, int]

    def get(self, key: str) -> Chunk:
        """未知 ID（包括跨报告命中）立即失败，不得进入重排器。"""
        return self.chunks[self.positions[key]]

    def neighbors(self, key: str) -> tuple[Chunk, ...]:
        """只取原文前后各一块，不用哈希 ID 推算位置。"""
        index = self.positions[key]
        return tuple(self.chunks[i] for i in (index - 1, index + 1) if 0 <= i < len(self.chunks))


class ChunkReader:
    """只缓存本次发布清单内校验过的文档，缓存随服务释放。"""

    def __init__(self, manifest: IndexManifest, root: Path):
        """绑定唯一版本，避免相同文档不同切分策略混用。"""
        self.index_version_id = manifest.index_version_id
        self.root = root.resolve(strict=True)
        self.inputs = {i.document_version_id: i for i in manifest.inputs}
        if len(self.inputs) != len(manifest.inputs):
            raise ValueError("清单中文档版本重复")
        self.read = lru_cache(maxsize=6)(self._read)

    def _read(self, version: str) -> DocumentChunks:
        """在同一份字节上校验和解析，加载时拒绝错版本、重复 ID 与损坏产物。"""
        item = self.inputs[version]
        path = item.chunk_artifact_path.resolve(strict=True)
        if not path.is_relative_to(self.root):
            raise ValueError("切分产物超出配置目录")
        data = path.read_bytes()
        if sha256(data).hexdigest() != item.chunk_artifact_sha256:
            raise ValueError("切分产物摘要不匹配")
        artifact = ChunkArtifact.model_validate_json(data)
        chunks = artifact.chunks
        positions = {c.chunk_id: i for i, c in enumerate(chunks)}
        if (artifact.document_version_id != version or any(c.document_version_id != version for c in chunks)
                or len(positions) != len(chunks) or len(chunks) != item.chunk_count):
            raise ValueError("切分产物与清单不一致")
        parents = row_parents(artifact)
        chunks = tuple(c.model_copy(update={"row_parent": parents.get(c.chunk_id)})
                       if c.row_parent or c.chunk_id in parents else c for c in chunks)
        return DocumentChunks(chunks, positions)
