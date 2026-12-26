"""CLI 与工作台共用策略工厂，保留 V1 的策略标识。"""
from functools import partial
from .components import Component, registry
from reportweave.rag.offline.parsing.cleaning import clean_document

from reportweave.infrastructure.settings import ChunkSettings
from reportweave.rag.offline.chunking.chunker import ChunkingConfig
from reportweave.rag.offline.chunking.table import split_by_rows, split_by_token_budget, split_whole_table
from reportweave.rag.offline.chunking.text import split_by_section, split_fixed_size
from reportweave.rag.offline.chunking.token_count import TOKEN_ENCODING


for stage, functions in {
    "text": {"fixed": split_fixed_size, "section": split_by_section},
    "table": {"rows": split_by_rows, "whole": split_whole_table, "tokens": split_by_token_budget},
    "cleaning": {"annual": clean_document},
}.items():
    for key, function in functions.items():
        registry.register(stage, Component(key, "1", function))


def chunking_config(settings: ChunkSettings) -> ChunkingConfig:
    text_strategy, table_strategy = settings.text_strategy, settings.table_strategy
    max_chars, overlap = settings.max_chars, settings.overlap
    include_section_path, rows_per_chunk = settings.include_section_path, settings.rows_per_chunk
    data_token_budget = settings.data_token_budget
    if overlap >= max_chars:
        raise ValueError("重叠必须小于正文字符上限")
    if include_section_path and text_strategy != "section":
        raise ValueError("仅适用于 section 策略")

    text_strategies = {
        "fixed": (partial(registry.execute, "text", "fixed", max_chars=max_chars, overlap=overlap),
                                 f"fixed:{max_chars}:overlap={overlap}"),
        "section": (
            partial(registry.execute, "text", "section", max_chars=max_chars, overlap=overlap, include_section_path=include_section_path),
            f"section:{max_chars}:overlap={overlap}:path={int(include_section_path)}",
        ),
    }
    table_strategies = {
        "rows": (partial(registry.execute, "table", "rows", rows_per_chunk=rows_per_chunk), f"rows:{rows_per_chunk}"),
        "whole": (partial(registry.execute, "table", "whole"), "whole"),
        "tokens": (partial(registry.execute, "table", "tokens", data_token_budget=data_token_budget),
                                   f"tokens:{TOKEN_ENCODING}:{data_token_budget}"),
    }
    split_text, text_key = text_strategies[text_strategy]
    split_table, table_key = table_strategies[table_strategy]
    return ChunkingConfig(split_text, split_table, text_key, table_key)
