"""本地单用户入口。仅此演示身份可读本机指定发布版本，不用作网络授权。"""

from contextlib import contextmanager

from reportweave.interfaces.runtime import check_control as check_control
from reportweave.agent.runtime.state import RunContext, configured_tool_limit
from reportweave.application.knowledge.report_scope import build_report_scope
from reportweave.infrastructure.document_store import DocumentStore

LOCAL_USER = "local-online"


@contextmanager
def local_search(documents: DocumentStore, version: str | None, *, use_reranker: bool = True):
    """单索引自动选择；存在多个版本时要求操作者明确指定。"""
    from reportweave.interfaces.runtime import search_runtime

    with search_runtime(version, use_reranker=use_reranker) as (search, manifest):
        def access(user: str):
            """仅本地 CLI 授予本版本的全量读取权限，拒绝其他调用者。"""
            if user != LOCAL_USER:
                raise PermissionError("无权访问本地演示目录")
            context = RunContext(caller_id=user, index_version_id=manifest.index_version_id,
                                 allowed_document_version_ids={i.document_version_id for i in manifest.inputs},
                                 max_model_calls=7, max_tool_calls=configured_tool_limit(), timeout_seconds=180)
            return context, manifest

        scope = build_report_scope(*access(LOCAL_USER), documents)
        yield search, scope, access


def chat_online(question, documents, search, access, model, sink):
    """真实检索复用手写 Agent、需求提取、程序验收和模型评审。"""
    from reportweave.agent.memory.session import InMemorySessionStore
    from reportweave.interfaces.runtime import build_chat

    chat = build_chat(documents, search, access, model, sink, InMemorySessionStore())
    return chat.execute_turn(question, caller_id=LOCAL_USER, session_id="cli")
