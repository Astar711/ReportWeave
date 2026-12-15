"""ReportWeave 的命令行入口。"""

import json
import sqlite3
import tomllib
from contextlib import closing
from dataclasses import asdict, dataclass
from enum import Enum
from functools import partial
from hashlib import file_digest
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import ApiException

from reportweave.domain.indexes import IndexManifest, IndexStrategy
from reportweave.evaluation.indexing.audit import audit_index
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.infrastructure.settings import ChunkSettings, IndexSettings, ParseSettings, load_settings
from reportweave.rag.offline.chunking.chunker import ChunkingConfig
from reportweave.rag.offline.chunking.service import chunk_file
from reportweave.rag.offline.chunking.table import split_by_rows, split_by_token_budget, split_whole_table
from reportweave.rag.offline.chunking.text import split_by_section, split_fixed_size
from reportweave.rag.offline.chunking.token_count import TOKEN_ENCODING
from reportweave.rag.offline.indexing.embedding import BgeM3Embedder
from reportweave.rag.offline.indexing.lexical import JiebaTokenizer
from reportweave.rag.offline.indexing.service import build_indexes
from reportweave.rag.offline.ingest.service import IngestSummary, ingest_reports
from reportweave.rag.offline.parsing.adapters import DoclingParser, MinerUParser
from reportweave.rag.offline.parsing.parser import PyMuPdfParser
from reportweave.rag.offline.parsing.service import parse_document


app = typer.Typer(no_args_is_help=True)
_STATUS_LABELS = {"created": "新增", "reused": "复用", "pending": "待核实", "failed": "失败"}


@dataclass(frozen=True)
class IngestConfig:
    """命令行入库所需的本地路径。"""

    source_directory: Path
    database_path: Path
    archive_directory: Path


class TextStrategyName(str, Enum):
    SECTION = "section"
    FIXED = "fixed"


class TableStrategyName(str, Enum):
    ROWS = "rows"
    WHOLE = "whole"
    TOKENS = "tokens"


class ParserName(str, Enum):
    PYMUPDF = "pymupdf"
    MINERU = "mineru"
    DOCLING = "docling"


@app.callback()
def main() -> None:
    """ReportWeave 年报核验工具。"""


@app.command()
def ingest(
    config: Annotated[Path, typer.Option("--config", help="入库配置文件路径")] = Path(
        "configs/ingest.toml"
    ),
) -> None:
    """从项目根目录运行，扫描并登记年报 PDF。"""

    try:
        settings = _load_config(config)
        if not settings.source_directory.is_dir():
            raise ValueError(f"扫描目录不存在或不是目录：{settings.source_directory}")
        store = DocumentStore(settings.database_path, settings.archive_directory)
        summary = ingest_reports(settings.source_directory, store)
    except (OSError, ValueError, sqlite3.Error) as error:
        typer.echo(f"入库失败：{error}", err=True)
        raise typer.Exit(code=1) from error

    _print_summary(summary)
    if summary.counts["failed"]:
        raise typer.Exit(code=1)


@app.command()
def parse(
    version_id: Annotated[str, typer.Argument(help="已登记的文档版本 ID")],
    config: Annotated[Path, typer.Option("--config", help="入库配置文件路径")] = Path("configs/ingest.toml"),
    output_dir: Annotated[Path, typer.Option("--output-dir", help="解析 JSON 输出目录")] = Path("artifacts/parsed"),
    mineru_json: Annotated[
        Path | None, typer.Option("--mineru-json", help="同一份归档 PDF 的 MinerU Content List V1")
    ] = None,
    parse_config: Annotated[Path | None, typer.Option("--parse-config", help="解析策略 TOML")] = None,
    engine: Annotated[ParserName | None, typer.Option("--engine")] = None,
    docling_ocr: Annotated[bool | None, typer.Option("--docling-ocr/--no-docling-ocr")] = None,
    mineru_row_lookahead: Annotated[int | None, typer.Option("--mineru-row-lookahead", min=0, max=30)] = None,
) -> None:
    """解析已归档的文档版本，保存带原文位置的 JSON。"""
    try:
        settings = _load_config(config)
        options = load_settings(parse_config, "parse", ParseSettings, {
            "engine": engine.value if engine else ("mineru" if mineru_json else None),
            "docling_ocr": docling_ocr, "mineru_row_lookahead": mineru_row_lookahead,
        })
        if not settings.database_path.is_file():
            raise FileNotFoundError(f"入库数据库不存在：{settings.database_path}")
        store = DocumentStore(settings.database_path, settings.archive_directory)
        if options.engine == "mineru":
            if mineru_json is None:
                raise ValueError("MinerU 导入需要 --mineru-json")
            parser = MinerUParser(mineru_json, row_lookahead=options.mineru_row_lookahead)
        elif mineru_json is not None:
            raise ValueError("--mineru-json 仅适用于 MinerU")
        elif options.engine == "docling":
            parser = DoclingParser(ocr=options.docling_ocr)
        else:
            parser = PyMuPdfParser()
        output = parse_document(version_id, store, parser, output_dir, parser_settings=options.model_dump())
    except (OSError, ValueError, LookupError, RuntimeError, ImportError, sqlite3.Error) as error:
        typer.echo(f"解析失败：{error}", err=True)
        raise typer.Exit(code=1) from error

    typer.echo(f"已保存解析结果：{output}")


@app.command()
def chunk(
    input_path: Annotated[
        Path, typer.Argument(exists=True, dir_okay=False, readable=True, help="清洗后 ParsedDocument JSON")
    ],
    output: Annotated[Path | None, typer.Option("--output", help="证据块 JSON 输出文件")] = None,
    config_path: Annotated[Path | None, typer.Option("--config", help="切分策略 TOML")] = None,
    archive_config: Annotated[Path | None, typer.Option("--archive-config", help="入库 TOML，用于绑定归档版本")] = None,
    text_strategy: Annotated[TextStrategyName | None, typer.Option("--text-strategy")] = None,
    table_strategy: Annotated[TableStrategyName | None, typer.Option("--table-strategy")] = None,
    max_chars: Annotated[int | None, typer.Option("--max-chars", min=1, help="正文字符上限")] = None,
    overlap: Annotated[int | None, typer.Option("--overlap", min=0, help="正文重叠字符数")] = None,
    include_section_path: Annotated[
        bool | None, typer.Option("--include-section-path/--no-include-section-path", help="为章节策略添加章节路径")
    ] = None,
    rows_per_chunk: Annotated[int | None, typer.Option("--rows-per-chunk", min=1, help="固定行组的目标行数")] = None,
    data_token_budget: Annotated[int | None, typer.Option("--data-token-budget", min=1, help="表格数据行 token 预算")] = None,
) -> None:
    """把一份清洗后年报切分成可供索引读取的证据块。"""
    try:
        settings = load_settings(config_path, "chunk", ChunkSettings, {
            "text_strategy": text_strategy, "table_strategy": table_strategy, "max_chars": max_chars,
            "overlap": overlap, "include_section_path": include_section_path, "rows_per_chunk": rows_per_chunk,
            "data_token_budget": data_token_budget,
        })
    except (OSError, ValueError) as error:
        typer.echo(f"切分配置无效：{error}", err=True)
        raise typer.Exit(code=1) from error
    text_strategy, table_strategy = TextStrategyName(settings.text_strategy), TableStrategyName(settings.table_strategy)
    max_chars, overlap = settings.max_chars, settings.overlap
    include_section_path, rows_per_chunk = settings.include_section_path, settings.rows_per_chunk
    data_token_budget = settings.data_token_budget
    if overlap >= max_chars:
        raise typer.BadParameter("重叠必须小于正文字符上限", param_hint="--overlap")
    if include_section_path and text_strategy != TextStrategyName.SECTION:
        raise typer.BadParameter("仅适用于 section 策略", param_hint="--include-section-path")

    text_strategies = {
        TextStrategyName.FIXED: (partial(split_fixed_size, max_chars=max_chars, overlap=overlap),
                                 f"fixed:{max_chars}:overlap={overlap}"),
        TextStrategyName.SECTION: (
            partial(split_by_section, max_chars=max_chars, overlap=overlap, include_section_path=include_section_path),
            f"section:{max_chars}:overlap={overlap}:path={int(include_section_path)}",
        ),
    }
    table_strategies = {
        TableStrategyName.ROWS: (partial(split_by_rows, rows_per_chunk=rows_per_chunk), f"rows:{rows_per_chunk}"),
        TableStrategyName.WHOLE: (split_whole_table, "whole"),
        TableStrategyName.TOKENS: (partial(split_by_token_budget, data_token_budget=data_token_budget),
                                   f"tokens:{TOKEN_ENCODING}:{data_token_budget}"),
    }
    split_text, text_key = text_strategies[text_strategy]
    split_table, table_key = table_strategies[table_strategy]
    config = ChunkingConfig(split_text, split_table, text_key, table_key)
    target = output if output is not None else Path("artifacts/chunks") / input_path.name
    try:
        store = None
        if archive_config is not None:
            archive = _load_config(archive_config)
            if not archive.database_path.is_file():
                raise FileNotFoundError(f"入库数据库不存在：{archive.database_path}")
            store = DocumentStore(archive.database_path, archive.archive_directory)
        result = chunk_file(input_path, config, target, store=store)
    except (OSError, ValueError, sqlite3.Error) as error:
        typer.echo(f"切分失败：{error}", err=True)
        raise typer.Exit(code=1) from error

    stats = result.stats
    typer.echo(f"已保存证据块：{result.output_path}")
    typer.echo(f"共 {stats.total_chunks} 块 | 正文 {stats.text_chunks} | "
               f"表格 {stats.table_chunks} | 仅供定位 {stats.reference_only_chunks}")


@app.command()
def index(
    input_paths: Annotated[
        list[Path] | None,
        typer.Argument(exists=True, dir_okay=False, readable=True, help="指定切分 JSON，省略时读取配置目录"),
    ] = None,
    config_path: Annotated[Path | None, typer.Option("--config", help="索引配置 TOML")] = None,
    archive_config: Annotated[Path, typer.Option("--archive-config", help="归档配置 TOML")] = Path(
        "configs/ingest.toml"
    ),
    output_directory: Annotated[Path | None, typer.Option("--output-dir", help="索引版本输出目录")] = None,
    model_directory: Annotated[Path | None, typer.Option("--model-dir", help="本地 BGE-M3 模型目录")] = None,
    device: Annotated[str | None, typer.Option("--device", help="编码设备，如 cpu、cuda 或 cuda:0")] = None,
) -> None:
    """从已登记的年报证据块建立关键词与向量索引。"""
    try:
        settings = load_settings(config_path, "index", IndexSettings, {
            "output_directory": output_directory, "model_directory": model_directory, "device": device,
        })
        paths = input_paths or sorted(settings.chunk_directory.glob("*.json"))
        if not paths:
            raise FileNotFoundError(f"没有找到切分产物：{settings.chunk_directory}")
        if settings.model_directory is None:
            raise ValueError("请在索引配置中设置 model_directory，或传入 --model-dir")

        archive = _load_config(archive_config)
        if not archive.database_path.is_file():
            raise FileNotFoundError(f"入库数据库不存在：{archive.database_path}")
        document_store = DocumentStore(archive.database_path, archive.archive_directory)
        lexical_strategy = IndexStrategy(key="jieba", parameters={
            "version": version("jieba"), "mode": "search",
        })
        if settings.user_dictionary is not None:
            with settings.user_dictionary.open("rb") as dictionary:
                lexical_strategy.parameters["user_dictionary_sha256"] = file_digest(dictionary, "sha256").hexdigest()
            lexical_strategy.parameters["user_dictionary"] = str(settings.user_dictionary.resolve())
        tokenizer = JiebaTokenizer(settings.user_dictionary)
        qdrant_url = str(settings.qdrant_url)
        with closing(QdrantClient(url=qdrant_url)) as client:
            client.info()
            typer.echo(f"准备构建 {len(paths)} 个切分产物的索引，编码设备 {settings.device}")
            embedder = BgeM3Embedder(
                settings.model_directory, device=settings.device,
                batch_size=settings.embedding_batch_size, max_length=settings.max_length,
            )
            result = build_indexes(
                paths, document_store=document_store, tokenizer=tokenizer, embedder=embedder,
                qdrant_client=client, qdrant_url=qdrant_url, output_directory=settings.output_directory,
                lexical_strategy=lexical_strategy,
                embedding_strategy=IndexStrategy(key="bge-m3", parameters={
                    "model_directory": str(settings.model_directory.resolve()),
                    "transformers_version": version("transformers"),
                    "dimension": embedder.dimension,
                    "max_length": embedder.max_length,
                    "pooling": "cls",
                    "normalization": "l2",
                    "device": str(embedder.device),
                    "dtype": "float16" if embedder.device.type == "cuda" else "float32",
                    "batch_size": embedder.batch_size,
                }),
                write_batch_size=settings.write_batch_size,
            )
    except (OSError, ValueError, LookupError, RuntimeError, ImportError, sqlite3.Error, ApiException) as error:
        typer.echo(f"索引构建失败：{error}", err=True)
        raise typer.Exit(code=1) from error

    manifest = result.manifest
    typer.echo(f"已发布索引版本 {manifest.index_version_id}，共 {len(manifest.inputs)} 个切分产物")
    typer.echo(f"关键词 {manifest.lexical.record_count} 条 | 向量 {manifest.vector.record_count} 条")
    typer.echo(f"构建清单：{result.manifest_path}")


@app.command("index-audit")
def index_audit(
    manifest_path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="已发布的索引清单")],
    archive_config: Annotated[Path, typer.Option("--archive-config", help="归档配置 TOML")] = Path(
        "configs/ingest.toml"
    ),
    output: Annotated[Path | None, typer.Option("--output", help="可选的新建 JSON 巡检报告")] = None,
) -> None:
    """只读检查两路索引的覆盖、范围过滤和归档原页。"""
    try:
        manifest = IndexManifest.model_validate_json(manifest_path.read_bytes())
        archive = _load_config(archive_config)
        url = manifest.vector.backend.parameters.get("url")
        if not isinstance(url, str) or not url.strip():
            raise ValueError("索引清单缺少 Qdrant 地址")
        with closing(QdrantClient(url=url, check_compatibility=False)) as client:
            report = audit_index(
                manifest,
                archive=DocumentStore(archive.database_path, archive.archive_directory, read_only=True),
                qdrant=client,
            )
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("x", encoding="utf-8") as stream:
                json.dump({"passed": report.passed, **asdict(report)}, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            typer.echo(f"巡检报告：{output}")
    except (OSError, ValueError, RuntimeError, sqlite3.Error, ApiException) as error:
        typer.echo(f"索引巡检失败：{error}", err=True)
        raise typer.Exit(code=1) from error

    status = "通过" if report.passed else "未通过"
    typer.echo(f"索引巡检{status}，版本 {report.index_version_id}，共 {report.input_count} 份切分产物")
    lexical = report.lexical_records if report.lexical_records is not None else "未核验"
    vectors = report.vector_records if report.vector_records is not None else "未核验"
    typer.echo(f"预期 {report.expected_records} 条 | 关键词 {lexical} | 向量 {vectors} | "
               f"过滤分组 {report.filter_scope_count} | 回链样本 {len(report.citation_samples)}")
    for issue in report.issues:
        typer.echo(issue, err=True)
    if not report.passed:
        raise typer.Exit(code=1)


def _load_config(config_path: Path) -> IngestConfig:
    """读取 TOML，相对路径以运行命令时的项目根目录为准。"""

    with config_path.open("rb") as config_file:
        config = tomllib.load(config_file)

    root = Path.cwd()
    required_paths = (
        ("source", "directory"),
        ("storage", "database"),
        ("storage", "archive_directory"),
    )
    paths: dict[tuple[str, str], Path] = {}
    for section, field in required_paths:
        values = config.get(section)
        value = values.get(field) if isinstance(values, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"配置 {config_path} 中的 {section}.{field} 必须是非空路径")
        paths[section, field] = root / value

    source_directory = paths["source", "directory"]
    return IngestConfig(
        source_directory=source_directory,
        database_path=paths["storage", "database"],
        archive_directory=paths["storage", "archive_directory"],
    )


def _print_summary(summary: IngestSummary) -> None:
    """展示逐文件结果及整批统计。"""

    for result in summary.results:
        label = _STATUS_LABELS[result.status]
        line = f"[{label}] {result.source_path}"
        if result.version is not None:
            line += f"（版本 ID：{result.version.version_id}）"
        if result.pending is not None:
            line += f"：{result.pending.reason}"
        if result.error:
            line += f"：{result.error}"
        typer.echo(line)

    counts = summary.counts
    totals = " | ".join(f"{label} {counts[status]}" for status, label in _STATUS_LABELS.items())
    typer.echo(f"共处理 {len(summary.results)} 份 PDF | {totals}")


if __name__ == "__main__":
    app()
