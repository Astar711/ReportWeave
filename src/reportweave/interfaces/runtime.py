"""CLI 与 HTTP 共用的受信索引及问答装配。"""

from contextlib import contextmanager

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
    root = index.output_directory.resolve(strict=True)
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

    with open_search(manifest, index, settings, fits=fits_search_result, use_reranker=use_reranker,
                     checkpoint=check_control) as search:
        yield search, manifest


def build_chat(documents: DocumentStore, search, access, model, sink, store, coordinator=None, *, names=None):
    """复用问答装配，调用方提供存储和运行隔离策略。"""
    from reportweave.agent.context.budget import ContextBudget, TiktokenCounter
    from reportweave.application.conversation.turn_execution import TurnExecutor
    from reportweave.application.verification.llm import make_extractor, make_judge
    from reportweave.application.verification.verifier import DefaultAnswerVerifier
    from reportweave.infrastructure.companies import company_names

    if names is None:
        names = company_names()
    chat = TurnExecutor(store=store, coordinator=coordinator, documents=documents, resolve_access=access, model=model,
                       search_service=search, event_sink=sink, company_names=names, counter=TiktokenCounter(),
                       budget=ContextBudget(context_window=32000, reserved_output=2048, safety_margin=1024),
                       policy=GuardPolicy(attempt_timeout=50), extractor=make_extractor(model.json_call, names),
                       verifier=DefaultAnswerVerifier(make_judge(model.json_call)))
    return chat
