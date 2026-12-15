from functools import partial

from reportweave.domain.parsed_documents import ParsedDocument, SourceLocation, TextBlock
from reportweave.rag.offline.chunking.chunker import ChunkingConfig, chunk_document
from reportweave.rag.offline.chunking.text import split_by_section, split_fixed_size


def test_annual_report_heading_path_can_be_included_in_retrieval_text():
    source = SourceLocation(pdf_page=8)
    headings = ("第三节 管理层讨论与分析", "一、主要业务", "（一）概述", "二、经营情况")
    document = ParsedDocument(document_version_id="sample", blocks=tuple(
        TextBlock(kind="heading", text=title, source=source) for title in headings
    ))
    text_strategy = partial(split_by_section, include_section_path=True)
    config = ChunkingConfig(text_strategy, lambda *_: (), "section:path", "unused")
    chunks = chunk_document(document, config)
    assert chunks[2].section_path == headings[:3]
    assert chunks[3].section_path == (headings[0], headings[3])
    assert chunks[2].text.startswith("章节：第三节 管理层讨论与分析 › 一、主要业务")
    assert chunks[2].sources == (source,)


def test_overlap_keeps_boundary_text_and_respects_character_budget():
    source = SourceLocation(pdf_page=1)
    block = TextBlock(kind="paragraph", text="前言：公司发布报告。后续内容。", source=source)
    fixed = split_fixed_size((block,), (), max_chars=4, overlap=2)
    assert fixed[0].text.endswith("公")
    assert "公司" in fixed[1].text
    section = split_by_section((block,), (), max_chars=8, overlap=2)
    assert len(section) > 1
    assert section[1].text.startswith(section[0].text[-2:])
    assert all(len(d.text) <= 8 and d.sources == (source,) for d in section)
