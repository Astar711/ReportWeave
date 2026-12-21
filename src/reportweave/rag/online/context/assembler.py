"""在单次检索预算内筛选原块；保留各块独立出处。"""

from collections.abc import Callable, Sequence

from reportweave.domain.chunks import Chunk
from reportweave.rag.online.context.chunk_reader import DocumentChunks
from reportweave.rag.online.context.expansion import expand_neighbors
from reportweave.rag.online.contracts import RankedCandidate


def assemble_evidence(ranked: Sequence[RankedCandidate], document: DocumentChunks, *,
                      limit: int, expand: bool, fits: Callable[[Sequence[Chunk]], bool]) -> tuple[Chunk, ...]:
    """先为首位与可引用证据留位，再按相关性组装窗口，组内恢复原文顺序。"""
    selected: dict[str, Chunk] = {}

    def add(chunk: Chunk) -> None:
        """只按原块 ID 去重，不把不同年度或不同口径的近似文本合并。"""
        if len(selected) < limit and chunk.chunk_id not in selected and fits([*selected.values(), chunk]):
            selected[chunk.chunk_id] = chunk

    if not ranked:
        return ()
    add(ranked[0].chunk)
    # 仅供定位的表格不能占满所有名额，仍按精排名次选取证据。
    for item in ranked:
        if any(c.usage == "evidence" for c in selected.values()):
            break
        if item.chunk.usage == "evidence":
            add(item.chunk)
    groups: list[set[str]] = []
    covered: set[str] = set()
    for item in ranked:
        anchor = item.chunk
        if anchor.chunk_id in covered:
            continue
        add(anchor)
        if anchor.chunk_id not in selected:
            continue
        window = {anchor.chunk_id}
        if expand and limit >= 3:
            for neighbor in expand_neighbors(anchor, document):
                add(neighbor)
                if neighbor.chunk_id in selected:
                    window.add(neighbor.chunk_id)

        # 合并相交窗口，合并组继承其中最高的相关性排名。
        overlaps = [i for i, group in enumerate(groups) if group & window]
        if overlaps:
            for i in reversed(overlaps[1:]):
                window.update(groups.pop(i))
            groups[overlaps[0]].update(window)
        else:
            groups.append(window)
        covered.update(window)
        if len(covered) == limit:
            break
    if not selected:
        raise ValueError("没有可在预算内完整返回的候选块")
    return tuple(selected[key] for group in groups for key in sorted(group, key=document.positions.__getitem__))
