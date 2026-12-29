"""CLI 与 HTTP 共用的受信索引及问答装配。"""

from contextlib import contextmanager
from os import getenv

from reportweave.agent.runtime.guards import GuardPolicy, RunStopped, current_control
from reportweave.agent.tools.report_tools import fits_search_result
from reportweave.domain.indexes import IndexManifest
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.infrastructure.settings import IndexSettings, OnlineSettings, load_settings
from reportweave.rag.online.report_search import open_search


def check_control() -> None:
    """在检索阶段之间检查 Agent 的协作式取消与单次调用期限。"""
    control = current_control.get()
    if control is not None:
        if control.token.cancelled():
            raise RunStopped("cancelled", "用户取消运行")
        if not control.remaining():
            raise TimeoutError("检索超时")


@contextmanager
def search_runtime(version: str | None = None, *, use_reranker: bool = True):
    """共享只读资源，发布清单和检索器成对打开与关闭。"""
    index = load_settings(None, "index", IndexSettings, {})
    settings = load_settings(None, "online", OnlineSettings, {})
    manifest = read_manifest(index.output_directory, version)
    with open_search(manifest, index, settings, fits=fits_search_result, use_reranker=use_reranker,
                     checkpoint=check_control) as search:
        yield search, manifest


def build_chat(documents: DocumentStore, search, access, model, sink, store, coordinator=None, *, names=None, memory_encode=None):
    """复用问答装配，调用方提供存储和运行隔离策略。"""
    from reportweave.agent.context.budget import ContextBudget, TiktokenCounter
    from reportweave.application.conversation.turn_execution import TurnExecutor
    from reportweave.application.verification.llm import make_extractor, make_judge
    from reportweave.application.verification.verifier import DefaultAnswerVerifier
    from reportweave.infrastructure.companies import company_names

    if names is None:
        names = company_names()
    # 默认策略由 GuardPolicy 统一维护，只传入显式设置的覆盖项。
    overrides = {
        field: value for field, key in (
            ("delivery_mode", "RW_DELIVERY_MODE"),
            ("row_delivery", "RW_ROW_DELIVERY"),
            ("reflection", "RW_REFLECTION_MODE"),
            ("mode", "RW_CONTEXT_POLICY"),
            ("execution", "RW_EXECUTION_POLICY"),
            ("task_state", "RW_TASK_STATE"),
            ("memory_input", "RW_MEMORY_INPUT"),
            ("history_search", "RW_HISTORY_SEARCH"),
            ("memory_retrieval", "RW_MEMORY_RETRIEVAL"),
            ("session_policy", "RW_SESSION_POLICY"),
            ("memory_mode", "RW_MEMORY_MODE"),
            ("evidence_view", "RW_EVIDENCE_VIEW"),
        ) if (value := getenv(key)) is not None
    }
    if getenv("RW_DEGRADED_SEARCH", "1") == "0":
        overrides["allow_degraded_search"] = False
    if getenv("RW_PARALLEL_READS", "0") == "1":
        overrides["parallel_reads"] = True
    if getenv("RW_MAX_COST_USD"):
        overrides["max_cost_usd"] = float(getenv("RW_MAX_COST_USD"))
    if getenv("RW_PROVIDER_ATTEMPTS"):
        overrides["max_provider_attempts"] = int(getenv("RW_PROVIDER_ATTEMPTS"))
    chat = TurnExecutor(store=store, coordinator=coordinator, documents=documents, resolve_access=access, model=model,
                       search_service=search, event_sink=sink, company_names=names, counter=TiktokenCounter(),
                       budget=ContextBudget(context_window=32000, reserved_output=2048, safety_margin=1024),
                       policy=GuardPolicy(attempt_timeout=50, **overrides),
                       financial_mode=getenv("RW_FINANCIAL_MODE", "off"),
                       extractor=make_extractor(model.json_call, names),
                       verifier=DefaultAnswerVerifier(make_judge(model.json_call), compose=model.json_call))
    if memory_encode is None and hasattr(search, "embedder"):
        memory_encode = lambda text: search.embedder.embed([text])[0]
    if memory_encode:
        from reportweave.infrastructure.memory_vectors import SessionVectors
        chat.memory_vectors = SessionVectors(memory_encode, getattr(getattr(search, "vectors", None), "engine", None))
    return chat


def read_manifest(directory, version=None):
    """按显式版本或启动指针读取受信清单，拒绝目录逃逸。"""
    root = directory.resolve(strict=True)
    # 多版本并存时仅使用明确发布的本地指针，命令行可指定旧版本回归。
    active = root / "active.txt"
    if version is None and active.is_file():
        version = active.read_text(encoding="utf8").strip()
    paths = [p for p in root.glob("*/manifest.json") if version is None or p.parent.name == version]
    if len(paths) != 1 or paths[0].resolve().parent.parent != root:
        raise ValueError("请用 --index 指定唯一的本地发布版本")
    manifest = IndexManifest.model_validate_json(paths[0].read_bytes())
    if manifest.index_version_id != paths[0].parent.name:
        raise ValueError("索引清单与所在目录不符")

    return manifest


def activate_index(target: str, expected: str, documents):
    """允许扩充文档，仅回退到前版时允许缩小范围，启动中的进程继续使用自己的资源。"""
    from tempfile import NamedTemporaryFile
    from pathlib import Path

    root = load_settings(None, "index", IndexSettings, {}).output_directory.resolve(strict=True)
    current = read_manifest(root)
    if current.index_version_id != expected:
        raise ValueError("当前活动版本与预期不符")
    if target == expected:
        raise ValueError("当前已是目标版本")
    with search_runtime(target) as (search, manifest):
        required = {item.document_version_id for item in current.inputs}
        target_docs = {item.document_version_id for item in manifest.inputs}
        previous = root / "previous.txt"
        rollback = previous.exists() and previous.read_text("utf8").strip() == target
        if not required <= target_docs and not rollback:
            raise ValueError("目标版本文档范围发生变化")
        for version in target_docs:
            document = documents.get_version(version)
            if document is None:
                raise ValueError("缺少文档登记")
            documents.verify_archive(document)
            search.reader.read(version)
        search.vectors.validate_collection()
        if (search.vectors.count_records() != manifest.vector.record_count
                or search.fts.count_records() != manifest.lexical.record_count):
            raise ValueError("目标索引记录数异常")
    with version_gate(root):
        if read_manifest(root) != current or read_manifest(root, target) != manifest:
            raise ValueError("活动版本或清单已改变")
        for name, value in (("previous.txt", expected), ("active.txt", target)):
            temporary = None
            try:
                with NamedTemporaryFile(dir=root, mode="w", encoding="utf8", delete=False) as handle:
                    temporary = Path(handle.name)
                    handle.write(value + "\n")
                temporary.replace(root / name)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)


@contextmanager
def version_gate(root):
    """切换与回收共用临界区。"""
    gate = root / ".activate.lock"
    with gate.open("x"):
        pass
    try:
        yield
    finally:
        gate.unlink(missing_ok=True)
