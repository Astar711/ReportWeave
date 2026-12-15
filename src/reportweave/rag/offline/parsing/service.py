"""将已登记的 PDF 解析为可复用的 JSON。"""

import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from reportweave.domain.parsed_documents import ParsedDocument
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.rag.offline.parsing.parser import PdfParser


def parse_document(
    version_id: str, store: DocumentStore, parser: PdfParser, output_dir: Path,
    *, parser_settings: dict[str, str | int | bool] | None = None,
) -> Path:
    """校验归档并解析指定版本，返回生成的 JSON 路径。"""

    if not re.fullmatch(r"[0-9A-Za-z_-]+", version_id):
        raise ValueError("文档版本 ID 格式无效")
    version = store.get_version(version_id)
    if version is None:
        raise LookupError(f"未登记的文档版本：{version_id}")

    store.verify_archive(version)
    document = ParsedDocument(
        document_version_id=version.version_id,
        blocks=parser.parse(version.archive_path),
        parser_settings=parser_settings,
        source_sha256=version.sha256,
    )
    output_path = output_dir / f"{version.version_id}.json"
    _write_parsed_document(document, output_path)
    return output_path


def _write_parsed_document(document: ParsedDocument, output_path: Path) -> None:
    """写完临时文件后再替换目标，避免发布不完整的结果。"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output_path.parent, delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(document.model_dump_json(indent=2))
        temporary_path.replace(output_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
