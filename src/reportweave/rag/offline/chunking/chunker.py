"""按文档顺序调用正文和表格切分策略，组装证据块。"""

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from reportweave.domain.chunks import Chunk, TableChunkContent
from reportweave.domain.parsed_documents import ParsedDocument, SourceLocation, TableBlock, TextBlock


@dataclass(frozen=True)
class ChunkDraft:
    """策略提供的内容与出处，由切分入口补上文档信息和 ID。"""

    text: str
    sources: tuple[SourceLocation, ...]
    usage: Literal["evidence", "reference_only"]
    table: TableChunkContent | None = None


TextStrategy = Callable[[tuple[TextBlock, ...], tuple[str, ...]], Sequence[ChunkDraft]]
TableStrategy = Callable[[TableBlock, tuple[TableBlock, ...], tuple[str, ...]], Sequence[ChunkDraft]]

_HEADING_LEVELS = (
    (1, re.compile(r"^第[一二三四五六七八九十百0-9]+[章节]")),
    (2, re.compile(r"^[一二三四五六七八九十百]+[、．.]")),
    (3, re.compile(r"^[（(][一二三四五六七八九十百]+[）)]")),
    (4, re.compile(r"^\d+(?:[、．.]\s*|\s+)")),
    (5, re.compile(r"^[（(]\d+[）)]")),
)
_UNIT_LABEL = re.compile(r"(?:金额)?单位\s*[:：]")


def _heading_level(heading: str) -> int:
    """识别年报中的标题编号，容许中间级别在解析时缺失。"""
    if match := re.match(r"^(\d+(?:[.．]\d+)+)(?=\D|$)", heading):
        return 4 + len(re.split(r"[.．]", match[1])) - 1
    return next((level for level, pattern in _HEADING_LEVELS if pattern.match(heading)), 100)


@dataclass(frozen=True)
class ChunkingConfig:
    """选择两类策略。策略键包含实现名称及影响切分的参数。"""

    text_strategy: TextStrategy
    table_strategy: TableStrategy
    text_strategy_key: str
    table_strategy_key: str

    def __post_init__(self) -> None:
        if not self.text_strategy_key.strip() or not self.table_strategy_key.strip():
            raise ValueError("切分策略键不能为空")


def _make_chunk_id(version_id: str, kind: str, strategy_key: str, anchors: tuple[int, ...], ordinal: int,
                   section_path: tuple[str, ...], draft: ChunkDraft) -> str:
    payload = json.dumps(
        [version_id, kind, strategy_key, anchors, ordinal, section_path, draft.text, draft.usage,
         [source.model_dump(mode="json") for source in draft.sources],
         draft.table.model_dump(mode="json") if draft.table else None],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def chunk_document(document: ParsedDocument, config: ChunkingConfig) -> tuple[Chunk, ...]:
    """按原文顺序提交正文和表格，返回带稳定 ID 的证据块。"""
    chunks: list[Chunk] = []
    pending: list[tuple[int, TextBlock]] = []
    previous_tables: list[TableBlock] = []
    heading_stack: list[tuple[int, str]] = []
    section_path: tuple[str, ...] = ()
    table_labels = set()
    table_titles = set()
    for table in document.blocks:
        if not isinstance(table, TableBlock):
            continue
        if table.period_source and table.period_label:
            table_labels.add((table.period_source.model_dump_json(), table.period_label.strip()))
        if table.unit_source and table.unit:
            table_labels.add((table.unit_source.model_dump_json(), None))
        if table.title_source and table.title:
            table_titles.add((table.title_source.model_dump_json(), table.title.strip()))

    def append_drafts(drafts: Sequence[ChunkDraft], kind: Literal["text", "table"],
                      strategy_key: str, anchors: tuple[int, ...]) -> None:
        for ordinal, draft in enumerate(drafts):
            chunks.append(Chunk(
                chunk_id=_make_chunk_id(document.document_version_id, kind, strategy_key, anchors, ordinal,
                                        section_path, draft),
                document_version_id=document.document_version_id,
                kind=kind,
                text=draft.text,
                section_path=section_path,
                sources=draft.sources,
                usage=draft.usage,
                table=draft.table,
            ))

    def flush_text() -> None:
        if pending:
            indices, blocks = zip(*pending)
            drafts = config.text_strategy(blocks, section_path)
            append_drafts(drafts, "text", config.text_strategy_key, indices)
            pending.clear()

    for index, block in enumerate(document.blocks):
        if isinstance(block, TableBlock):
            flush_text()
            drafts = config.table_strategy(block, tuple(previous_tables), section_path)
            append_drafts(drafts, "table", config.table_strategy_key, (index,))
            previous_tables.append(block)
            continue
        source_key = block.source.model_dump_json()
        label_key = (source_key, block.text.strip())
        if label_key in table_labels or (
            (source_key, None) in table_labels and _UNIT_LABEL.match(block.text.strip())
            and "\n" not in block.text.strip()
        ):
            continue
        if block.kind == "heading" and (heading := block.text.strip()):
            flush_text()
            level = _heading_level(heading)
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, heading))
            section_path = tuple(title for _, title in heading_stack)
        if label_key in table_titles:
            continue
        pending.append((index, block))

    flush_text()
    return tuple(chunks)
