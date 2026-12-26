"""独立 Docling 运行时，仅使用本地模型。"""
import sys
from pathlib import Path
from pydantic import TypeAdapter

from reportweave.domain.parsed_documents import ParsedBlock
from reportweave.rag.offline.parsing.adapters import DoclingParser


if __name__ == "__main__":
    source, output, ocr = sys.argv[1:]
    blocks = DoclingParser(ocr=ocr == "1").parse(Path(source))
    Path(output).write_bytes(TypeAdapter(tuple[ParsedBlock, ...]).dump_json(blocks))
