"""同章节正文固定向前、向后各取一块。表格上下文由离线切分器保留。"""

from reportweave.domain.chunks import Chunk
from reportweave.rag.online.context.chunk_reader import DocumentChunks


def expand_neighbors(chunk: Chunk, document: DocumentChunks) -> tuple[Chunk, ...]:
    """限制同节、同用途、相邻页；不跨表格拼接，也不替换来源。"""
    if chunk.kind != "text" or not chunk.section_path:
        return ()
    result = []
    for other in document.neighbors(chunk.chunk_id):
        if other.kind != "text" or other.section_path != chunk.section_path or other.usage != chunk.usage:
            continue
        before = document.positions[other.chunk_id] < document.positions[chunk.chunk_id]
        left, right = (other, chunk) if before else (chunk, other)
        gap = right.sources[0].pdf_page - left.sources[-1].pdf_page
        if 0 <= gap <= 1:
            result.append(other)
    return tuple(result)
