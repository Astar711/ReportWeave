"""上传的实验年报仅在本次请求内可见。一次构建可供多组参数及问题复用。"""
from dataclasses import dataclass, replace
from hashlib import sha256
from time import perf_counter
from typing import Annotated, Literal
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pymupdf
from pydantic import PrivateAttr, BaseModel, ConfigDict, Field

from reportweave.domain.documents import ReportIdentity
from reportweave.infrastructure.database.settings import DatabaseSettings
from reportweave.infrastructure.pgsearch_store import PgSearchStore
from reportweave.infrastructure.pgvector_store import PgVectorStore
from reportweave.rag.core.configuration import Retrieval, Slicing
from reportweave.rag.core.registry import chunking_config
from reportweave.rag.offline.chunking.chunk_builder import make_artifact
from reportweave.rag.offline.indexing.postgres import populate
from reportweave.rag.offline.parsing.parser import PyMuPdfParser
from reportweave.rag.offline.pipeline import process_blocks
from reportweave.rag.online.context.chunk_reader import DocumentChunks
from reportweave.rag.online.pipeline import execute


class Experiment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    _export: bytes | None = PrivateAttr(default=None)
    identity: ReportIdentity
    slicing: Slicing = Slicing()
    retrieval: Retrieval = Retrieval()
    index: Literal["exact", "hnsw"] = "hnsw"
    queries: list[Annotated[str, Field(min_length=1, max_length=512, pattern=r"\S")]] = Field(
        default_factory=list, max_length=10)
    modes: list[Literal["bm25", "dense", "hybrid"]] = Field(default_factory=list, max_length=3)

    def strategies(self):
        for mode in dict.fromkeys(self.modes or [self.retrieval.mode]):
            yield Retrieval.model_validate({**self.retrieval.model_dump(), "mode": mode})


@dataclass(frozen=True)
class TrialReader:
    index_version_id: str
    document: DocumentChunks

    def read(self, version):
        if self.document.chunks[0].document_version_id != version:
            raise ValueError("文档不匹配")
        return self.document


def prepare(data, plan):
    """整份解析后清洗以保留跨页信息，拒收加密、空白与超限文件。"""
    digest = sha256(data).hexdigest()
    if not data.startswith(b"%PDF-"):
        raise ValueError("需要 PDF")
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if not pdf.is_pdf or pdf.needs_pass or not 1 <= len(pdf) <= 600:
                raise ValueError("无效页数或加密文件")
            pages = len(pdf)
            parser = PyMuPdfParser()
            blocks = []
            for page in pdf if plan.slicing.parser == "pymupdf" else ():
                blocks.extend(parser.parse_page(page, detect_tables=plan.slicing.detect_tables))
                if len(blocks) > 50000:
                    raise ValueError("块数超限")
    except pymupdf.FileDataError as exc:
        raise ValueError("无法打开 PDF") from exc
    if plan.slicing.parser != "pymupdf":
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from reportweave.rag.core.components import parse
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.pdf"
            path.write_bytes(data)
            export = path.with_suffix(".json")
            if plan._export:
                export.write_bytes(plan._export)
            blocks = parse(path, plan.slicing, export)
    sample, chunks = process_blocks(blocks, digest, digest, plan.slicing)
    if not 1 <= len(chunks) <= 10000:
        raise ValueError("切片数量无效")
    artifact = make_artifact(digest, digest, chunking_config(plan.slicing), chunks, plan.identity)
    return dict(**sample, pages=pages, sha256=digest, stats=artifact.stats), artifact


def compare(search, artifact, plan, connection, guard, authorize):
    """同连接共享未提交的两路索引，正常返回和异常退出都回滚。"""
    strategies = list(plan.strategies())
    version = uuid4().hex
    table = "rw_trial_" + version
    chunks = artifact.chunks
    positions = {chunk.chunk_id: i for i, chunk in enumerate(chunks)}
    if len(positions) != len(chunks):
        raise ValueError("重复切片")
    reader = TrialReader(version, DocumentChunks(chunks, positions))
    vectors = PgVectorStore(connection, table, dimension=search.embedder.dimension)
    lexical = PgSearchStore(connection, table)
    trial = replace(search, reader=reader, vectors=vectors, fts=lexical)
    started = perf_counter()
    rows = []
    def encode(texts):
        # 只在编码批次内持有 GPU 锁，建表、分词和写库期间让在线问答运行。
        with guard:
            return search.embedder.embed(texts)

    def tokenize(text):
        with guard:
            return search.tokenizer.tokenize(text)

    with connection.transaction(force_rollback=True):
        connection.execute("SET LOCAL statement_timeout = '120s'")
        populate(connection, vectors, lexical, [artifact], set(positions),
                 SimpleNamespace(embed=encode), SimpleNamespace(tokenize=tokenize),
                 write_batch_size=8, hnsw=plan.index == "hnsw")
        build_ms = round((perf_counter() - started) * 1000, 2)
        for query in plan.queries:
            authorize()
            for strategy in strategies:
                with guard:
                    start = perf_counter()
                    hits = execute(trial, strategy, query=query, limit=strategy.result_limit,
                                   index_version_id=version, document_version_id=artifact.document_version_id)
                    elapsed = round((perf_counter() - start) * 1000, 2)
                rows.append(dict(query=query, mode=strategy.mode, elapsed_ms=elapsed,
                                 hits=[dict(id=c.chunk_id, text=c.text[:400],
                                            pages=sorted({s.pdf_page for s in c.sources})) for c in hits]))
    return dict(build_ms=build_ms, rows=rows, index=plan.index)


def run_trial(data, plan, search, guard, authorize):
    sample, artifact = prepare(data, plan)
    if not plan.queries:
        return sample
    authorize()
    params = DatabaseSettings.load().url().translate_connect_args(username="user", database="dbname")
    try:
        with psycopg.connect(**params, autocommit=True) as connection:
            sample.update(compare(search, artifact, plan, connection, guard, authorize))
    except psycopg.Error as exc:
        raise RuntimeError("实验数据库不可用") from exc
    return sample
