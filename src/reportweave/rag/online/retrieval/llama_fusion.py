"""可选实验组件。只把已授权的块 ID 和名次传给 LlamaIndex。"""
from functools import cache
from collections.abc import Iterable

from reportweave.rag.online.contracts import FusionCandidate, RetrievalHit


@cache
def _components():
    try:
        from llama_index.core.llms import MockLLM
        from llama_index.core.retrievers import BaseRetriever, QueryFusionRetriever
        from llama_index.core.schema import NodeWithScore, TextNode
    except ModuleNotFoundError as exc:
        if exc.name != "llama_index":
            raise
        raise RuntimeError("请安装 scripts/requirements-llama.txt 中的可选依赖") from exc

    class RankedList(BaseRetriever):
        def __init__(self, channel, ranks):
            super().__init__()
            self.channel = channel
            self.ranks = ranks

        def _retrieve(self, query_bundle):
            # 两个后端的原始分值方向不同，统一用负名次排序。
            return [NodeWithScore(node=TextNode(id_=key, text=key), score=-row[self.channel])
                    for key, row in self.ranks.items() if self.channel in row]

    return RankedList, QueryFusionRetriever, MockLLM


def llama_rrf(hits: Iterable[RetrievalHit], *, k: int, limit: int) -> tuple[FusionCandidate, ...]:
    """框架固定 k=60，首位分母为 60。按项目规则用块 ID 打破同分。"""
    if k != 60 or limit < 1:
        raise ValueError("LlamaIndex RRF 仅支持 k=60，limit 必须为正")
    ranks = {}
    for hit in hits:
        if hit.rank < 1 or hit.channel not in ("bm25", "dense"):
            raise ValueError("无效的召回名次或通道")
        row = ranks.setdefault(hit.chunk_id, {})
        row[hit.channel] = min(row.get(hit.channel, hit.rank), hit.rank)
    if not ranks:
        return ()

    for channel in ("bm25", "dense"):
        positions = sorted(row[channel] for row in ranks.values() if channel in row)
        if positions != list(range(1, len(positions)+1)):
            raise ValueError("框架要求每路名次连续且唯一")
    RankedList, QueryFusionRetriever, MockLLM = _components()
    fusion = QueryFusionRetriever(
        [RankedList("bm25", ranks), RankedList("dense", ranks)], llm=MockLLM(), num_queries=1,
        mode="reciprocal_rerank", similarity_top_k=len(ranks), use_async=False,
    )
    nodes = fusion.retrieve("ranked-candidates")
    if len(nodes) != len(ranks) or {n.node.node_id for n in nodes} != ranks.keys():
        raise ValueError("融合结果与输入候选不一致")
    candidates = [FusionCandidate(n.node.node_id, ranks[n.node.node_id].get("bm25"),
                                  ranks[n.node.node_id].get("dense"), n.get_score(raise_error=True))
                  for n in nodes]
    return tuple(sorted(candidates, key=lambda c: (-c.rrf_score, c.chunk_id))[:limit])
