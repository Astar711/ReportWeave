"""正文切分的两个并列策略入口。

在 ChunkingConfig.text_strategy 中选择 split_fixed_size（定长基线）
或 split_by_section（章节内按自然边界切分），即可做策略对照。
两个入口各自生成 ChunkDraft，共用下面的文本拼接与出处映射函数。
"""

import re
from dataclasses import replace

from reportweave.domain.parsed_documents import SourceLocation, TextBlock
from reportweave.rag.offline.chunking.chunker import ChunkDraft


_SENTENCE_END = re.compile(r'(?:[。！？!?]+|\.(?=\s|$))[”’」』）"\']*')
_SourceSpan = tuple[int, int, SourceLocation]


# 两种策略共用的文本拼接与出处映射。
def _join_blocks(blocks: tuple[TextBlock, ...]) -> tuple[str, list[_SourceSpan]]:
    """用空行拼接非空文本，记录每个原始块在拼接文本中的左闭右开范围。"""
    parts = []
    spans = []
    offset = 0
    for block in blocks:
        text = block.text.strip()
        if text:
            parts.append(text)
            spans.append((offset, offset + len(text), block.source))
            offset += len(text) + 2
    return "\n\n".join(parts), spans


def _build_draft(text: str, spans: list[_SourceSpan], start: int, end: int) -> ChunkDraft | None:
    """从指定范围生成草稿，按原文顺序保留与有效文字相交的唯一出处。"""
    fragment = text[start:end]
    content = fragment.strip()
    if not content:
        return None
    # 先去掉片段两端的空白，避免把只碰到空白的原文块算作出处。
    start += len(fragment) - len(fragment.lstrip())
    end -= len(fragment) - len(fragment.rstrip())
    sources = []
    for left, right, source in spans:
        if left >= end:
            break
        if right > start and source not in sources:
            sources.append(source)
    return ChunkDraft(text=content, sources=tuple(sources), usage="evidence")


# 策略一：定长基线。
def split_fixed_size(
    blocks: tuple[TextBlock, ...], section_path: tuple[str, ...], *,
    max_chars: int = 500, overlap: int = 0,
) -> tuple[ChunkDraft, ...]:
    """按字符切分，重叠长度也以字符计。章节路径由编排层写入正式块。"""
    if max_chars < 1 or not 0 <= overlap < max_chars:
        raise ValueError("块长度必须为正，重叠长度必须小于块长度且不能为负")
    text, spans = _join_blocks(blocks)
    drafts = []
    for start in range(0, len(text), max_chars - overlap):
        end = min(start + max_chars, len(text))
        if draft := _build_draft(text, spans, start, end):
            drafts.append(draft)
        if end == len(text):
            break
    return tuple(drafts)


# 策略二：章节内按段落和句子边界切分。
def split_by_section(
    blocks: tuple[TextBlock, ...], section_path: tuple[str, ...], *, max_chars: int = 500,
    include_section_path: bool = False, overlap: int = 0,
) -> tuple[ChunkDraft, ...]:
    """在章节内优先保留段落和句子。字符上限针对正文，可选添加章节前缀。"""
    if max_chars < 1 or not 0 <= overlap < max_chars:
        raise ValueError("块长度必须为正，重叠长度必须小于块长度且不能为负")
    text, spans = _join_blocks(blocks)
    body_limit = max_chars - overlap
    segments = []
    for start, end, _ in spans:
        if end - start <= body_limit:
            segments.append((start, end))
            continue
        boundaries = [match.end() for match in _SENTENCE_END.finditer(text, start, end)]
        for boundary in (*boundaries, end):
            if boundary > start:
                segments.extend((left, min(left + body_limit, boundary))
                                for left in range(start, boundary, body_limit))
                start = boundary

    drafts = []
    start = end = None
    previous_start = None
    for left, right in segments:
        if start is None:
            start = left
        elif right - start > body_limit:
            # 沿用上一块尾部，给本块实际正文留足空间。
            prefix = start if previous_start is None else max(previous_start, start - overlap, end - max_chars)
            if draft := _build_draft(text, spans, prefix, end):
                drafts.append(draft)
            previous_start = start
            start = left
        end = right
    if start is not None:
        prefix = start if previous_start is None else max(previous_start, start - overlap, end - max_chars)
        if draft := _build_draft(text, spans, prefix, end):
            drafts.append(draft)
    if include_section_path and section_path:
        prefix = "章节：" + " › ".join(section_path)
        drafts = [replace(draft, text=f"{prefix}\n{draft.text}") for draft in drafts]
    return tuple(drafts)
