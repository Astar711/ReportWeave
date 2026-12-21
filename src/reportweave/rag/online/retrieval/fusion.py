"""以名次融合，避免直接比较方向相反的 BM25 与余弦分数。"""

from collections.abc import Iterable

from reportweave.rag.online.contracts import FusionCandidate, RetrievalHit


def reciprocal_rank_fusion(hits: Iterable[RetrievalHit], *, k: int, limit: int) -> tuple[FusionCandidate, ...]:
    """同一渠道重复返回同一个 ID 时只计最佳名次。"""
    if k < 1 or limit < 1:
        raise ValueError("RRF 参数必须为正")
    ranks: dict[str, dict[str, int]] = {}
    for hit in hits:
        if hit.rank < 1:
            raise ValueError("名次从 1 开始")
        row = ranks.setdefault(hit.chunk_id, {})
        row[hit.channel] = min(hit.rank, row.get(hit.channel, hit.rank))
    candidates = [
        FusionCandidate(key, row.get("bm25"), row.get("dense"), sum(1 / (k + r) for r in row.values()))
        for key, row in ranks.items()
    ]
    return tuple(sorted(candidates, key=lambda c: (-c.rrf_score, c.chunk_id))[:limit])
