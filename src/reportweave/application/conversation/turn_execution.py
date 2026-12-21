"""同步多轮问答入口。服务端确认身份，应用层复核历史并决定候选回答能否交付。"""

from reportweave.observability import tracing as obs
import json
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from threading import Event, Lock

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import TypeAdapter

from reportweave.agent.context.budget import ContextBudget, TokenCounter
from reportweave.agent.memory.session import EvidenceRef, SessionStore, SessionTurn
from reportweave.agent.prompts.system import build_system_prompt
from reportweave.agent.runtime.events import EventRecorder, EventSink
from reportweave.agent.runtime.guards import CancellationToken, GuardPolicy
from reportweave.agent.runtime.loop import RunResult, run_agent
from reportweave.agent.runtime.middleware import Middleware
from reportweave.agent.runtime.state import RunContext, RunState
from reportweave.agent.tools.contracts import ListReportsResult, SearchReportInput, SearchReportResult, ToolError
from reportweave.agent.tools.report_tools import SearchService
from reportweave.domain.report_scope import ReportScope
from reportweave.application.knowledge.report_scope import build_report_scope
from reportweave.application.answering.assembler import Delivery
from reportweave.application.verification.requirements import Extractor, extract_requirements
from reportweave.application.verification.verifier import AnswerVerifier, DefaultAnswerVerifier, Review
from reportweave.domain.access import AccessDenied
from reportweave.domain.answers import Answer
from reportweave.domain.indexes import IndexManifest
from reportweave.infrastructure.document_store import DocumentStore


ANSWER_SCHEMA = json.dumps(Answer.model_json_schema(), ensure_ascii=False, separators=(",", ":"))
_TOOL_RESULT = TypeAdapter(ToolError | ListReportsResult | SearchReportResult)


@dataclass(frozen=True)
class TurnResult:
    """运行状态与交付结果分开。未通过核验时不暴露候选答案或内部消息。"""

    state: RunState
    answer: str | None
    delivery: Delivery | None = None


class SessionCoordinator:
    """进程内按入队顺序放行。同一存储的多个服务实例应共享此协调器。"""

    def __init__(self):
        self._lock = Lock()
        self._queues: dict[tuple[str, str], deque[Event]] = {}

    @contextmanager
    def acquire(self, caller_id: str, session_id: str) -> Iterator[None]:
        key = (caller_id, session_id)
        ticket = Event()
        with self._lock:
            queue = self._queues.setdefault(key, deque())
            queue.append(ticket)
            if len(queue) == 1:
                ticket.set()
        try:
            # 等待及整轮问答都在全局锁外进行，其他会话可以继续执行。
            ticket.wait()
            yield
        finally:
            with self._lock:
                queue.remove(ticket)
                if queue:
                    queue[0].set()
                else:
                    del self._queues[key]


def _build_turn(question: str, result: RunResult, history: tuple[SessionTurn, ...],
                scope: ReportScope) -> SessionTurn:
    """从原始工具轨迹提取来源。保守继承历史授权，避免换算等衍生回答绕过撤权。"""
    if not result.answer:
        raise ValueError("无法保存空回答")
    versions = {doc for turn in history for doc in turn.document_version_ids}
    refs: dict[EvidenceRef, None] = {}
    for call, message in result.tool_exchanges():
        receipt = _TOOL_RESULT.validate_json(message.content)
        if isinstance(receipt, ToolError) or (
            call["name"] == "list_reports" and isinstance(receipt, ListReportsResult)
        ):
            # 目录和版本冲突等错误可能涉及整个可见范围。
            versions.update(r.document_version_id for r in scope.reports)
        elif call["name"] == "search_report_content" and isinstance(receipt, SearchReportResult):
            params = SearchReportInput.model_validate(call["args"])
            doc = scope.resolve(params.stock_code, params.report_year)
            if doc is None:
                raise ValueError("无法确认检索来源")
            versions.add(doc)  # 零命中同样依赖被查年报。
            for hit in receipt.hits:
                if hit.document_version_id != doc:
                    raise ValueError("检索来源与授权年报不一致")
                if hit.usage == "evidence":
                    refs[EvidenceRef(document_version_id=doc, chunk_id=hit.chunk_id)] = None
        else:
            raise ValueError("无法确认工具来源")

    return SessionTurn(run_id=result.state.run_id, question=question, answer=result.answer,
                       index_version_id=scope.index_version_id, document_version_ids=frozenset(versions),
                       evidence_refs=tuple(refs))


class TurnExecutor:
    """复用服务实例。resolve_access 在排队后返回最新的服务端运行条件和索引清单。"""

    def __init__(
        self, *, store: SessionStore, documents: DocumentStore,
        resolve_access: Callable[[str], tuple[RunContext, IndexManifest]],
        model: BaseChatModel, search_service: SearchService, budget: ContextBudget, counter: TokenCounter,
        is_deliverable: Callable[[str, RunResult], bool] | None = None,
        verifier: AnswerVerifier | None = None, extractor: Extractor | None = None,
        coordinator: SessionCoordinator | None = None, company_names: Mapping[str, str] | None = None,
        middleware: tuple[Middleware, ...] = (),
        policy: GuardPolicy | None = None, event_sink: EventSink | None = None,
    ):
        self.store = store
        self.documents = documents
        self.resolve_access = resolve_access
        self.model = model
        self.search_service = search_service
        self.budget = budget
        self.counter = counter
        # 保留原有布尔核验接口供旧调用方迁移；新入口默认启用结构化核验。
        self.is_deliverable = is_deliverable
        self.verifier = verifier or (DefaultAnswerVerifier() if is_deliverable is None else None)
        self.extractor = extractor
        self.coordinator = coordinator or SessionCoordinator()
        self.company_names = company_names
        self.middleware = middleware
        self.policy = policy
        self.event_sink = event_sink

    @obs.observed("history.load", count=True)
    def _load_history(self, caller_id: str, session_id: str, scope: ReportScope) -> tuple[SessionTurn, ...]:
        visible = {r.document_version_id for r in scope.reports}
        return tuple(turn for turn in self.store.load(caller_id, session_id)
                     if turn.index_version_id == scope.index_version_id
                     and turn.document_version_ids.issubset(visible))

    def execute_turn(self, question: str, *, caller_id: str, session_id: str,
             cancellation: CancellationToken | None = None,
             request_access: Callable[[str], tuple[RunContext, IndexManifest]] | None = None) -> TurnResult:
        """caller_id 由可信认证入口传入。未通过核验或取消的结果不提交。"""
        if not isinstance(question, str) or not question.strip():
            raise ValueError("问题不能为空")
        if any(not isinstance(v, str) or not v or v != v.strip() for v in (caller_id, session_id)):
            raise ValueError("用户和会话 ID 必须是非空且无首尾空白的字符串")

        with self.coordinator.acquire(caller_id, session_id):
            context, manifest = (request_access or self.resolve_access)(caller_id)
            if context.caller_id != caller_id:
                raise ValueError("运行身份与当前用户不一致")
            scope = build_report_scope(context, manifest, self.documents)
            history = self._load_history(caller_id, session_id, scope)
            pairs = [(HumanMessage(content=t.question), AIMessage(content=t.answer)) for t in history]
            recorder = EventRecorder(self.event_sink, context) if self.event_sink is not None else None
            chain = (recorder, *self.middleware) if recorder else self.middleware

            denied = False

            @obs.observed("access.recheck")
            def recheck():
                """保守检查整轮可见范围，覆盖目录、工具结果、历史与待核验材料。"""
                nonlocal denied
                if denied:
                    raise AccessDenied("本轮授权复核失败")
                if request_access is None:
                    return
                denied = True
                validate(*request_access(caller_id))
                denied = False

            def validate(current, latest):
                """身份、索引和初始可见范围必须持续有效。"""
                if current.caller_id != caller_id or latest != manifest:
                    raise AccessDenied("运行身份或索引发生变化")
                visible = build_report_scope(current, latest, self.documents)
                if not set(scope.reports).issubset(visible.reports):
                    raise AccessDenied("本轮资料范围已缩小")

            @contextmanager
            def guard(call):
                """在实际调用外层复核，避免拒绝被转换为可继续的工具错误。"""
                if call.kind not in ("model", "tool"):
                    yield
                    return
                # 运行循环会将部分异常收敛为失败状态，复核失败后本轮不得恢复。
                recheck()
                yield
                recheck()

            if request_access is not None:
                chain = (*chain, guard)
            review = None
            prompt = None
            model_question = question
            if self.verifier is not None:
                task = extract_requirements(question, history, companies=self.company_names, extractor=self.extractor)
                review = Review(task, scope, self.verifier)
                prompt = build_system_prompt() + "\n事实回答只输出符合以下 JSON Schema 的 JSON 对象，不要 Markdown 代码围栏。简单对话可用纯文本。" + (
                    "事实 ID 应与任务要求一致。facts 的元素只含 id、metric、year、value、unit、citation 及有依据的可选口径，不复制 stock_code、report_year、source。所有金额必须有 facts，citation.quote 逐字复制证据，保留原始金额和单位。行证据必须逐字复制完整科目行（含“其中：”前缀和两列），即使金额相同也必须严格区分营业总收入和营业收入，按 row_evidence.scope 填 basis；普通正文引文未明写合并或母公司时 basis 省略，未明写已重述或未重述时 restated 省略，不要猜测。"
                    'table 是事实 ID 数组，例如 "table":["f1","f2"]。禁止输出表头、表格行、Markdown、金额或计算结果作为 ID。'
                    '图表示例 "chart":{"kind":"line","fact_ids":["f1","f2"]}。仅请求图时省略 table。'
                    "value 写不含千分位逗号的十进制字符串。引用保留原始逗号。跨年取数尽量引用本期行完整的两年度数值。"
                    "外层仍是 JSON。text 字符串内用 Markdown 组织回答，换行按 JSON 转义。"
                    "先说结论，按需用短段落和列表解释，正文不重复绘制已有的结构化表格。"
                    "text 与 limitations 不要出现工具名、内部 ID、字段名或实现过程。目录查询不需要引用或技术性限制。"
                    "严格按任务中的 id、year、metric 与 report_year 对应各事实，year 是财年列，report_year 是来源年报。"
                    "禁止输出 comparisons 字段。差额和增长率由程序计算并追加。只提供原始操作数的 facts，不自行生成派生事实。"
                    "只在正文中给出有 facts 支持的数值，不附带无关增速。引文截取含指标、数值和单位的最短连续原文。"
                    "确实无法取得的事实 ID 放入 unavailable，"
                    "并在 limitations 说明缺项，不把未命中视作零。" + ANSWER_SCHEMA
                )
                # 提取结果可能含用户原话，始终留在用户消息层级。
                if task.facts or task.deliverables or task.ambiguities:
                    model_question += "\n任务要求（以原问为准）：" + task.model_dump_json(
                        exclude={"original_question", "semantic_requirements"}
                    )
            result = run_agent(
                model_question, model=self.model, context=context, scope=scope, search_service=self.search_service,
                budget=self.budget, counter=self.counter, history=pairs, company_names=self.company_names,
                middleware=chain, policy=self.policy, cancellation=cancellation, review=review, system_prompt=prompt,
            )
            committed = False
            try:
                recheck()
                if result.state.status != "completed" or not result.answer:
                    return TurnResult(result.state, None)
                delivery = review.delivery if review else None
                if delivery:
                    result = replace(result, answer=delivery.text)
                if self.is_deliverable and not self.is_deliverable(question, result):
                    return TurnResult(result.state, None)
                turn = _build_turn(question, result, history, scope)
                if cancellation and cancellation.cancelled():
                    return TurnResult(result.state, None)
                recheck()  # 核验期间也可能退出登录或撤销权限。
                if hasattr(self.store, "append_delivery"):
                    self.store.append_delivery(caller_id, session_id, turn, delivery)
                else:
                    self.store.append(caller_id, session_id, turn)
                committed = True
                return TurnResult(result.state, result.answer, delivery)
            finally:
                if recorder:
                    status = "committed" if committed else "withheld"
                    if committed and review and review.delivery and review.delivery.pending_review:
                        status = "pending_review"
                    recorder.decision(result.state.run_id, "delivery", status,
                                      result.state.model_calls)
