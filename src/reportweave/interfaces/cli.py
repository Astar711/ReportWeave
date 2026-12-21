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
from reportweave.infrastructure.vector_store import open_qdrant
from qdrant_client.http.exceptions import ApiException

from reportweave.interfaces.accounts import app as accounts_app
from reportweave.domain.indexes import IndexManifest, IndexStrategy
from reportweave.evaluation.indexing.audit import audit_index
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.infrastructure.settings import ChunkSettings, IndexSettings, ParseSettings, load_settings
from reportweave.rag.offline.chunking.chunker import ChunkingConfig
from reportweave.rag.offline.chunking.chunk_builder import chunk_file
from reportweave.rag.offline.chunking.table import split_by_rows, split_by_token_budget, split_whole_table
from reportweave.rag.offline.chunking.text import split_by_section, split_fixed_size
from reportweave.rag.offline.chunking.token_count import TOKEN_ENCODING
from reportweave.rag.offline.indexing.embedding import BgeM3Embedder
from reportweave.rag.offline.indexing.lexical import JiebaTokenizer
from reportweave.rag.offline.indexing.index_builder import build_indexes
from reportweave.rag.offline.ingest.report_import import IngestSummary, ingest_reports
from reportweave.rag.offline.parsing.adapters import DoclingParser, MinerUParser
from reportweave.rag.offline.parsing.parser import PyMuPdfParser
from reportweave.rag.offline.parsing.document_parser import parse_document


app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)
app.add_typer(accounts_app, name="accounts")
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
        with closing(open_qdrant(url=qdrant_url)) as client:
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


@app.command("verify-rows")
def verify_rows(output: Path, archive_config: Path = Path("configs/ingest.toml")):
    """校验存量切分产物并另存增强版，禁止覆盖已有目录。"""
    from reportweave.rag.offline.chunking.rows import enrich
    from reportweave.rag.offline.chunking.chunk_builder import ChunkArtifact, _write_chunk_result

    config = _load_config(archive_config)
    store = DocumentStore(config.database_path, config.archive_directory, read_only=True)
    root = load_settings(None, "index", IndexSettings, {}).chunk_directory.resolve()
    if output.resolve().parent != root:
        raise typer.BadParameter("输出须为切分目录的新子目录")
    paths = sorted(root.glob("*.json"))
    if not paths:
        raise typer.BadParameter("缺少切分产物")
    output.mkdir(exist_ok=False)
    for path in paths:
        artifact = ChunkArtifact.model_validate_json(path.read_bytes())
        version = store.get_version(artifact.document_version_id)
        if not version or version.sha256 != artifact.source_sha256 or version.identity != artifact.report_identity:
            raise ValueError("切分产物与归档不匹配")
        store.verify_archive(version)
        chunks = enrich(artifact.chunks, version.archive_path, version.identity.report_year)
        added = len(chunks) - len(artifact.chunks)
        stats = artifact.stats.model_copy(update={"total_chunks": len(chunks),
                                                 "table_chunks": sum(c.kind == "table" for c in chunks)})
        enhanced = artifact.model_copy(update={"stats": stats, "chunks": chunks})
        _write_chunk_result(output / path.name, enhanced)
        typer.echo(f"{path.name} 新增 {added} 条行级证据")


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
        with closing(open_qdrant(url=url, check_compatibility=False)) as client:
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


@app.command("chat-demo")
def chat_demo(database: Path = typer.Option(Path("artifacts/demo-runs.sqlite3"), "--database"),
              scenario: str = typer.Option("normal", "--scenario", help="normal/trim/revoke/timeout/cancel")):
    """运行两轮模拟问答（非真实披露），验证补查与会话记忆。"""
    from reportweave.interfaces.chat_demo import run_demo
    from reportweave.observability.sqlite_run_store import SQLiteRunStore

    if scenario not in {"normal", "trim", "revoke", "timeout", "cancel"}:
        raise typer.BadParameter("未知演示场景")
    for row in run_demo(SQLiteRunStore(database), scenario):
        typer.echo(json.dumps(row, ensure_ascii=False))
        if not row["answer"]:
            raise typer.Exit(1)


@app.command("chat-live")
def chat_live(database: Path = typer.Option(Path("artifacts/demo-runs.sqlite3"), "--database"),
              extract: bool = typer.Option(True, "--extract/--no-extract"),
              judge: bool = typer.Option(True, "--judge/--no-judge")):
    """使用 DeepSeek API 验收两轮模拟年报问答，有调用费用，默认提取需求并独立评审。"""
    from reportweave.infrastructure.deepseek import DeepSeekChat, DeepSeekError
    from reportweave.interfaces.chat_demo import run_demo
    from reportweave.observability.sqlite_run_store import SQLiteRunStore

    try:
        model = DeepSeekChat.from_env()
        for row in run_demo(SQLiteRunStore(database), live_model=model, extract=extract, judge=judge):
            typer.echo(json.dumps({"mock_reports": True, **row}, ensure_ascii=False))
            if not row["answer"]:
                raise typer.Exit(1)
    except DeepSeekError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    except (TimeoutError, ValueError, KeyError):
        typer.echo("请求超时或结构化输出校验失败", err=True)
        raise typer.Exit(1) from None


def _online_session(index: str | None, *, rerank: bool = True):
    """打开本地只读归档与受信清单。"""
    from reportweave.interfaces.online import local_search

    config = _load_config(Path("configs/ingest.toml"))
    documents = DocumentStore(config.database_path, config.archive_directory, read_only=True)
    return documents, local_search(documents, index, use_reranker=rerank)


@app.command("search")
def search(query: str, code: str, year: int, limit: int = typer.Option(5, min=1, max=20),
           index: str | None = None, rerank: bool = True):
    """仅在本地搜索一份真实年报，输出块、用途和出处。"""
    from reportweave.agent.tools.contracts import SearchReportInput, ToolError
    from reportweave.agent.tools.report_tools import search_report_content

    params = SearchReportInput(query=query, stock_code=code, report_year=year, limit=limit)
    _, session = _online_session(index, rerank=rerank)
    with session as (service, scope, _):
        result = search_report_content(params, scope, service)
        typer.echo(result.model_dump_json())
        if isinstance(result, ToolError):
            raise typer.Exit(1)


@app.command("search-audit")
def search_audit(index: str | None = None, rows: bool = False):
    """六份真实年报对照 RRF 与模型精排，不调用外部 LLM。"""
    from reportweave.evaluation.online import audit_rows, audit_search

    _, session = _online_session(index)
    with session as (service, scope, _):
        for row in (audit_rows if rows else audit_search)(service, scope):
            typer.echo(json.dumps(row))


@app.command("chat-online")
def chat_online_command(question: str, index: str | None = None):
    """使用真实年报和 DeepSeek 问答，会发送问题和命中内容并产生 API 费用。"""
    from reportweave.infrastructure.deepseek import DeepSeekChat
    from reportweave.interfaces.online import chat_online
    from reportweave.observability.sqlite_run_store import SQLiteRunStore

    from pydantic import TypeAdapter
    from reportweave.application.conversation.turn_execution import TurnResult

    model = DeepSeekChat.from_env()
    documents, session = _online_session(index)
    from reportweave.observability.tracing import cli_task
    with session as (service, _, access), cli_task() as tracking:
        result = chat_online(question, documents, service, access, model,
                             SQLiteRunStore(Path("artifacts/online-runs.sqlite3")))
        tracking["outcome"] = "completed" if result.answer else "failed"
        typer.echo(TypeAdapter(TurnResult).dump_json(result).decode())
        if not result.answer:
            raise typer.Exit(1)


@app.command("trace")
def trace(run_id: str, database: Path | None = typer.Option(None, "--database"), online: bool = False):
    """仅回查本地演示身份的脱敏轨迹。"""
    from reportweave.interfaces.chat_demo import DEMO_USER
    from reportweave.observability.sqlite_run_store import SQLiteRunStore

    from reportweave.interfaces.online import LOCAL_USER

    default = "artifacts/online-runs.sqlite3" if online else "artifacts/demo-runs.sqlite3"
    events = SQLiteRunStore(database or Path(default)).load(LOCAL_USER if online else DEMO_USER, run_id)
    if not events:
        typer.echo("运行不存在或不可见", err=True)
        raise typer.Exit(1)
    for event in events:
        typer.echo(json.dumps(asdict(event), default=str, ensure_ascii=False))


if __name__ == "__main__":
    app()
