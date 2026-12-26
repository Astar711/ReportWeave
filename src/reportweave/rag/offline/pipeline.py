"""已登记原件的单页试切。预览产物不能冒充完整文档索引。"""
from reportweave.rag.core.components import parse, sidecar
from hashlib import sha256
import pymupdf

from reportweave.domain.parsed_documents import ParsedDocument
from reportweave.rag.core.registry import chunking_config
from reportweave.rag.offline.chunking.chunker import chunk_document
from reportweave.rag.core.components import registry
from reportweave.rag.offline.parsing.parser import PyMuPdfParser


def preview(document, page, settings):
    data = document.archive_path.read_bytes()
    if sha256(data).hexdigest()!=document.sha256:
        raise ValueError("原件校验失败")
    with pymupdf.open(stream=data,filetype="pdf") as pdf:
        if not 1 <= page <= len(pdf):
            raise ValueError("无效页码")
        blocks = (PyMuPdfParser().parse_page(pdf[page-1], detect_tables=settings.detect_tables)
                  if settings.parser == "pymupdf" else parse(document.archive_path, settings, sidecar(document), page))
        total = len(pdf)
    result, _ = process_blocks(blocks, document.version_id, document.sha256, settings)
    return dict(page=page, pages=total, **result)


def process_blocks(blocks, version, digest, settings):
    """单页和全文使用同一清洗、切分及抽样逻辑。"""
    parsed = ParsedDocument(document_version_id=version, blocks=blocks, source_sha256=digest)
    cleaned = registry.execute("cleaning", "annual", parsed, strip_headers=settings.strip_headers,
                             normalize_tables=settings.normalize_tables,
                             link_tables=settings.link_tables) if settings.clean else parsed
    chunks = chunk_document(cleaned,chunking_config(settings))
    return dict(parsed=len(blocks),cleaned=len(cleaned.blocks),count=len(chunks),
                samples=[dict(kind=c.kind,text=c.text[:4096],usage=c.usage) for c in chunks[:30]]), chunks
