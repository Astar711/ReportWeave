"""单次年报问答的同步 Agent Loop。模型决定下一步，运行时控制可用工具和预算。"""

from reportweave.observability import tracing as obs
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from uuid import uuid4

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolCall, ToolMessage
from langchain_core.runnables import Runnable
from langchain_core.tools import StructuredTool
from pydantic import ValidationError

from reportweave.agent.context.budget import ContextBudget, ContextOverflowError, TokenCounter
from reportweave.agent.context.builder import build_context
from reportweave.agent.prompts.system import build_system_prompt
from reportweave.agent.runtime.events import EventRecorder, EventSink
from reportweave.agent.runtime.guards import CancellationToken, GuardPolicy, RowDelivery, RunGuards, RunStopped
from reportweave.agent.runtime.middleware import ContextStats, Invocation, Middleware, intercept
from reportweave.agent.runtime.state import RunContext, RunState, RunStatus
from reportweave.agent.tools.contracts import SearchReportResult, ToolError
from reportweave.application.verification.evidence import collect_evidence
from reportweave.agent.tools.registry import build_report_tools
from reportweave.agent.tools.report_tools import SearchService
from reportweave.domain.report_scope import ReportScope
from reportweave.application.verification.contracts import VerificationResult


@dataclass(frozen=True)
class RunResult:
    """保留本次消息轨迹。只有正常结束时才提供候选答案。"""

    state: RunState
    messages: tuple[BaseMessage, ...]
    answer: str | None

    def tool_exchanges(self) -> Iterator[tuple[ToolCall, ToolMessage]]:
        """按轮配对原始请求与回执。不同轮可复用 ID，中止时只返回已有回执。"""
        pending: dict[str, ToolCall] = {}
        for message in self.messages:
            if isinstance(message, AIMessage):
                if pending:
                    raise ValueError("进入下一轮前缺少工具回执")
                pending = {call["id"]: call for call in message.tool_calls}
            elif isinstance(message, ToolMessage):
                call = pending.pop(message.tool_call_id, None)
                if call is None:
                    raise ValueError("工具回执缺少对应请求或重复返回")
                yield call, message
        if pending and self.state.status == "completed":
            raise ValueError("已完成的运行缺少工具回执")


def _invoke_model(model: Runnable, messages: list[BaseMessage]) -> AIMessage:
    """调用模型，检查响应类型、工具参数解析结果和同轮调用 ID。"""
    response = model.invoke(list(messages))
    if not isinstance(response, AIMessage) or response.invalid_tool_calls:
        raise ValueError("模型未返回有效的助手消息")
    ids = [call.get("id") for call in response.tool_calls]
    if any(not key or not key.strip() for key in ids) or len(set(ids)) != len(ids):
        raise ValueError("同轮工具调用 ID 缺失或重复")
    return response


def _execute_tool_calls(
    response: AIMessage, tools: dict[str, StructuredTool], messages: list[BaseMessage], guards: RunGuards,
    chain: tuple[Middleware, ...], run_id: str, round_number: int,
) -> None:
    """按请求顺序执行，只允许访问本次注册的工具。"""
    for call in response.tool_calls:
        key = guards.before_tool(call)
        invocation = Invocation("tool", run_id, round_number, call["id"], call["name"])
        # 模型生成的未知工具名不能作为观测属性外发。
        label = call["name"] if call["name"] in tools else "unknown"
        with obs.span("tool." + label, "TOOL", round=round_number) as tool_span, intercept(chain, invocation):
            guards.check()
            tool = tools.get(call["name"])
            try:
                if guards.warn_repetition(key):
                    error = ToolError(code="repeated_call", message="相同请求未取得新结果，请调整查询或说明缺项。")
                elif tool is None:
                    error = ToolError(code="invalid_input", message="该工具不可用，请检查可用工具列表。")
                else:
                    error = None
                    result = tool.invoke({**call, "type": "tool_call"})
            except RunStopped:
                raise
            except Exception:
                error = ToolError(code="execution_failed", message="工具执行异常。")
            finally:
                invocation.attempts = tuple(guards.attempts)
            guards.check()
            if error is not None:
                result = ToolMessage(content=error.model_dump_json(), tool_call_id=call["id"], status="error")
            if error is None or error.code != "repeated_call":
                guards.record_result(key, result.content)
            if result.status == "error":
                tool_span.set_status(obs.trace.StatusCode.ERROR)
                obs.failure("tool_error")
            invocation.result = result
        messages.append(result)


@obs.observed("agent.run", "AGENT")
def row_permission(mode: RowDelivery, calls: list[ToolCall], replies: Sequence[ToolMessage]) -> str:
    """仅判断当前批次能否尝试行交付，授权永远不能代替事实核验。"""
    if mode == "auto":
        return "auto"
    if mode == "off":
        return "off"
    if not calls or any(c["name"] != "search_report_content" for c in calls):
        return "mixed"
    if any(c["args"].get("delivery_policy") != "if_complete" for c in calls):
        return "explore"
    if len(replies) != len(calls):
        return "incomplete"
    for call, reply in zip(calls, replies):
        if reply.tool_call_id != call["id"] or reply.status != "success":
            return "error"
        try:
            result = SearchReportResult.model_validate_json(reply.content)
        except ValidationError:
            return "error"  # 业务错误也可能由工具以成功消息返回。
        if not any(h.usage == "evidence" for h in result.hits):
            return "no_evidence"
    return "authorized"


def run_agent(
    question: str,
    *,
    model: BaseChatModel,
    context: RunContext,
    scope: ReportScope,
    search_service: SearchService,
    budget: ContextBudget,
    counter: TokenCounter,
    history: Sequence[tuple[HumanMessage, AIMessage]] = (),
    company_names: Mapping[str, str] | None = None,
    system_prompt: str | None = None,
    middleware: tuple[Middleware, ...] = (),
    review: Callable[[RunResult], VerificationResult] | None = None,
    history_tool: StructuredTool | tuple[StructuredTool, ...] | None = None,
    event_sink: EventSink | None = None,
    policy: GuardPolicy | None = None,
    cancellation: CancellationToken | None = None,
) -> RunResult:
    """用本次运行的授权范围绑定工具，循环到模型作答或触发停止条件。"""
    # history 只接收应用层已复核授权的历史问答，不写入本次运行轨迹。
    # 入口先检查问题与授权范围。校验失败直接抛出 ValueError，此时还没有启动运行事件。
    if not question.strip():
        raise ValueError("问题不能为空")
    if scope.index_version_id != context.index_version_id or any(
        report.document_version_id not in context.allowed_document_version_ids for report in scope.reports
    ):
        raise ValueError("年报范围与当前运行的索引或授权不一致")

    # 一次请求只生成一个 run_id，串联后续各轮模型和工具调用。
    from .checkpoint import active
    run_id = journal.data["run_id"] if (journal := active.get()) else uuid4().hex
    if state := obs.current.get():
        state.run_id = run_id
        state.root.set_attribute("rw.run_id", run_id)
    guards = RunGuards(context, policy or GuardPolicy(), cancellation or CancellationToken())
    chain = middleware
    if event_sink is not None:
        # 把记录器放在最外层，最先进入、最后退出。*middleware 按顺序展开调用方提供的中间件。
        chain = (EventRecorder(event_sink, context), *middleware)
    # run 表示整次运行。即使在 with 内 return，也会先执行中间件的退出逻辑。
    run = Invocation("run", run_id)
    with intercept(chain, run):
        result = _run_loop(question, model, guards, scope, search_service, company_names,
                           system_prompt, run_id, chain, budget, counter, history, review, history_tool)
        # 只把最终状态交给运行级记录器，供它读取终止原因。
        run.result = result.state
        node = obs.trace.get_current_span()
        node.set_attribute("rw.status", result.state.status)
        node.set_attribute("rw.repairs", result.state.repairs)
        if result.state.status != "completed":
            node.set_status(obs.trace.StatusCode.ERROR)
            if result.state.status != "failed":
                obs.failure(result.state.status)
        return result


def _run_loop(
    question: str, model: BaseChatModel, guards: RunGuards, scope: ReportScope,
    search_service: SearchService, company_names: Mapping[str, str] | None,
    system_prompt: str | None, run_id: str, chain: tuple[Middleware, ...],
    budget: ContextBudget, counter: TokenCounter, history: Sequence[tuple[HumanMessage, AIMessage]],
    review: Callable[[RunResult], VerificationResult] | None,
    history_tool: StructuredTool | tuple[StructuredTool, ...] | None = None,
) -> RunResult:
    """在一次运行内重复调用模型、执行工具并按核验反馈修正答案。"""
    # 本次运行的完整轨迹，只追加消息。每轮独立构建模型输入，不能用裁剪结果覆盖它。
    messages: list[BaseMessage] = []
    # None 使用默认规则。调用方可传自定义全文，显式空串用于无提示词对照实验。
    if system_prompt is None:
        system_prompt = build_system_prompt()
    if system_prompt:
        messages.append(SystemMessage(content=system_prompt))
    messages.append(HumanMessage(content=question))

    # 闭包在退出时读取最新计数与消息，让所有终止分支返回统一的 RunResult。
    def finish(status: RunStatus, reason: str | None, answer: str | None = None) -> RunResult:
        """生成当前运行快照，只有外层 return 才会退出循环。"""
        state = RunState(run_id=run_id, status=status, stop_reason=reason,
                         model_calls=guards.model_calls, tool_calls=guards.tool_calls,
                         search_attempts=guards.search_attempts, repairs=guards.repairs)
        return RunResult(state, tuple(messages), answer)

    try:
        # 每次运行只创建一次工具。bind_tools 向模型声明工具，by_name 供程序按名称执行。
        guards.check()
        tools = build_report_tools(scope, guards.wrap_search(search_service), company_names=company_names,
                                   agent_delivery=guards.policy.row_delivery == "agent")
        if history_tool is not None:
            tools.extend(history_tool if isinstance(history_tool, tuple) else (history_tool,))
        by_name = {tool.name: tool for tool in tools}
        session = getattr(review, "session", None) if guards.policy.delivery_mode != "legacy" else None
        reflection = review.reflection if session and guards.policy.reflection != "off" else None
        if reflection and reflection.can_revise:
            amend = reflection.tool(review)
            tools.append(amend)
            by_name[amend.name] = amend
        submit = None
        if session and session.mode != "reference":
            from reportweave.application.verification.submission import Submission
            if reflection:
                from reportweave.application.verification.reflection import ReflectiveSubmission as Submission
            submit = StructuredTool.from_function(lambda **kwargs: "已接收，等待核验", name="submit_answer",
                args_schema=Submission, description="独立提交答案。仅交新增或更改的事实绑定，分析和附加引文整体替换。")
            tools.append(submit)
        bound_model = model.bind_tools(tools)
        quick = getattr(type(review), "quick_request", None)
        from .harness import RunHarness
        from reportweave.agent.context.allocation import Allocation
        from .spend import current
        policy = guards.policy
        harness = RunHarness(review, guards) if quick and policy.mode in ("adaptive","offload","guided") else None
        allocation = Allocation(policy.mode, counter, budget) if policy.model_aware and quick else None
        from reportweave.agent.context.evidence_views import EvidenceViews
        views = None
        if session and allocation and policy.evidence_view != "full":
            views = EvidenceViews(policy.evidence_view, session, counter)
            session.view_events = views.events
        from .execution_budget import ExecutionBudget
        execution = (ExecutionBudget(review, scope, guards, current.get())
                     if session and quick and policy.execution != "fixed" else None)
        planned = quick(review, company_names) if quick and guards.context.max_tool_calls else None
        if planned:
            name, args = planned
            action = AIMessage(content="", tool_calls=[dict(name=name, args=args, id="quick-" + run_id)])
            guards.check_batch(1)
            messages.append(action)
            _execute_tool_calls(action, by_name, messages, guards, chain, run_id, 1)
            raw = None if guards.missing_channels else review.quick_answer(finish("completed", "快速查询"))
            if raw:
                messages.append(AIMessage(content=raw))
                proposal = finish("completed", "快速查询", raw)
                with guards.attempt():
                    verdict = review(proposal)
                guards.check()
                recorder = next((m for m in chain if isinstance(m, EventRecorder)), None)
                if recorder:
                    recorder.decision(run_id, "verification", verdict.status, 1)
                if verdict.status == "pass":
                    return proposal
                if verdict.status == "reject":
                    return finish("failed", "快速查询未通过核验")
                review.state.route = "fallback"
                messages.append(HumanMessage(name="verification_feedback", content=review.state.feedback(verdict, review.task, guards)))
        while True:
            guards.check_model()
            # 有工具回执后，最后一次推理仅用于交付，避免把剩余轮次消耗在无机会读取的调用上。
            finalize = quick is not None and guards.tool_calls > 0 and (
                guards.model_calls + 1 >= guards.context.max_model_calls
                or guards.tool_calls >= guards.context.max_tool_calls)
            active_tools = [] if finalize else tools
            base = messages
            current_question = question
            progress = review.progress if quick else ""
            choices = session.refresh(finish("running", None), review.task) if session else {}
            if execution:
                hint = execution.update(review, choices, guards, allocation.forecast)
                finalize = finalize or guards.tool_calls >= guards.tool_limit
                if finalize:
                    active_tools = []
            if harness:
                if guards.model_calls >= harness.models:
                    return finish("budget_exhausted", "动态推理额度耗尽")
                base, active_tools, hint = harness.prepare(messages, guards, tools, counter, budget.context_window,
                                                           choices=choices)
                progress = (progress + "\n" + hint).strip()
                finalize = not active_tools
                by_name = {tool.name: tool for tool in active_tools}
            if session:
                import json
                base = session.project(base)
                progress = "本轮可选行[编号,来源年度,口径]及已保存绑定，允许自行取证：" + json.dumps(
                    dict(rows=choices, saved=list(session.saved)), ensure_ascii=False, separators=(",", ":")) + (
                        "\n" + hint if (harness or execution) and hint else "")
                plan = getattr(review, "financial", None)
                if plan and plan.hints:
                    suggestions = {k: v for k, v in plan.hints.items() if k not in session.saved}
                    if suggestions:
                        progress += "\n候选科目仅供搜索，不代表含义相同。可补查、修订或保留原问。" + json.dumps(
                            dict(list(suggestions.items())[:6]), ensure_ascii=False)
                if getattr(review, "search_feedback", ""):
                    progress += "\n需补证：" + review.search_feedback
                if reflection:
                    reflection.independent(review, model, guards)
                    progress += "\n" + reflection.progress(review, guards, show_limits=not harness)
                    memory = getattr(review, "memory_context", None)
                    current_question = review.task.original_question + (memory() if memory else "") + "\n当前任务假设（原问优先）：" + review.task.model_dump_json(
                        exclude={"original_question", "semantic_requirements"})
                if finalize and submit:
                    active_tools = [submit]
            if guards.missing_channels:
                progress += ("\n本轮检索不完整，缺少 " + ", ".join(sorted(guards.missing_channels)) +
                             "。核对可见原行后再提交，必要时补查。不能据此断言报告未披露。")
            turn_budget = budget
            turn_model = model
            build_options = {}
            if allocation:
                turn_budget = allocation.plan(base, review.task, session, finalize)
                if views:
                    base, memo = views.prepare(base, review, choices, turn_budget, allocation, finalize)
                    if memo:
                        progress += "\n" + memo
                    if views.exposed and not finalize:
                        active_tools = [*active_tools, views.reader]
                        by_name[views.reader.name] = views.reader
                if allocation.dynamic:
                    aliases = session.refs if session else {}
                    pins = {aliases[rows[0][0]] for rows in choices.values() if len(rows)==1}
                    if session:
                        pins.update((f.citation.document_version_id, f.citation.chunk_id)
                                    for f in session.saved.values())
                    build_options = dict(expected_growth=allocation.forecast, aliases=aliases,
                                         pinned_evidence=frozenset(pins), trigger=allocation.thresholds(),
                                         history_share=allocation.history_share)
                    if policy.mode == "guided":
                        used = counter.count_request(base, active_tools)
                        progress += (f"\n本次输入余量粗估{max(0,turn_budget.max_input_tokens-used)}，"
                                     f"下批回执预计{allocation.forecast}，输出上限{turn_budget.reserved_output} Token。")
            if session and session.mode == "render" and not (allocation and allocation.dynamic):
                limit = session.output_limit(review.task, budget)
                turn_budget = turn_budget.model_copy(update={"reserved_output": limit})
            if "max_tokens" in getattr(type(model), "model_fields", {}) and (allocation or session and session.mode=="render"):
                turn_model = model.model_copy(update={"max_tokens": turn_budget.reserved_output})
            # 工具回执会改变输入长度。每轮用实际绑定的工具计算预算，超限不进入模型中间件。
            try:
                with obs.span("context.build", round=guards.model_calls + 1):
                    # 每轮替换进度摘要，原始消息、工具回执和持久化历史保持不变。
                    inputs = base
                    if progress:
                        inputs = list(base)
                        pos = int(isinstance(inputs[0], SystemMessage))
                        inputs[pos] = HumanMessage(content=current_question + "\n" + progress)
                    try:
                        view = build_context(inputs, budget=turn_budget, counter=counter, tools=active_tools,
                                             history=history, **build_options)
                    except ContextOverflowError:
                        if inputs is base or allocation or guards.missing_channels:
                            raise
                        view = build_context(base, budget=turn_budget, counter=counter, tools=active_tools, history=history)
                    if allocation:
                        allocation.record(view, turn_budget, current.get())
            except ContextOverflowError as exc:
                return finish("budget_exhausted", f"上下文{exc}")
            except Exception:
                obs.failure("context_error")
                return finish("failed", "上下文构建失败")
            guards.check()
            stats = ContextStats(view.original_tokens, view.budget.used_tokens, view.budget.is_estimated,
                                 view.removed_groups, view.deduplicated_hits)
            invocation = Invocation("model", run_id, guards.model_calls + 1, context_stats=stats)
            with obs.span("agent.inference", round=guards.model_calls + 1,
                          context_tokens=view.budget.used_tokens,
                          removed_groups=view.removed_groups), intercept(chain, invocation):
                # 在中间件进入后再次检查，计数只覆盖真正发起的模型尝试。
                with guards.attempt():
                    guards.model_calls += 1
                    if trace := getattr(review,"memory_trace",None):
                        trace.agent(view.messages, view.history_indices)
                    response = _invoke_model(
                        turn_model.bind_tools(active_tools) if harness or finalize or turn_model is not model or active_tools is not tools else bound_model,
                        list(view.messages))
                invocation.result = response
            guards.check()
            # 先保存 AIMessage 中的请求，后续每条 ToolMessage 通过调用 ID 与请求配对。
            messages.append(response)
            # 没有工具请求时，非空文本作为候选答案。completed 也可能是澄清提问，仍需业务核验。
            submissions = [c for c in response.tool_calls if submit and c["name"] == "submit_answer"]
            if submissions and len(response.tool_calls) != 1:
                for call in response.tool_calls:
                    error = ToolError(code="invalid_input", message="提交必须独立进行，本批未执行。")
                    messages.append(ToolMessage(content=error.model_dump_json(), status="error", tool_call_id=call["id"]))
                continue
            if not response.tool_calls or submissions:
                # Submission is a terminal protocol message, not a search. It consumes a model turn.
                if submissions:
                    call = submissions[0]
                    messages.append(ToolMessage(content="已接收，等待核验", tool_call_id=call["id"], name=call["name"]))
                    answer = json.dumps(call["args"], ensure_ascii=False)
                else:
                    answer = response.text.strip()
                if not submissions and ("<｜｜DSML｜｜" in answer or "<|DSML|" in answer):
                    # 不解析、不执行正文中的伪工具调用。重试仍受模型和时间预算限制。
                    messages[-1] = AIMessage(content="工具协议错误")
                    if guards.model_calls >= guards.context.max_model_calls:
                        return finish("failed", "工具协议错误，未获得有效回答")
                    messages.append(HumanMessage(name="verification_feedback", content=(
                        "上轮工具协议无效。禁止在正文写工具标签。"
                        + ("仅输出最终回答 JSON。" if finalize else "请使用原生工具调用或输出最终回答 JSON。"))))
                    continue
                if not answer:
                    obs.failure("empty_answer")
                    return finish("failed", "模型未返回答案或工具调用")
                # 候选快照供核验器读取。未注入 review 时，直接交给调用方处理。
                candidate = finish("completed", "模型已返回候选答案", answer)
                if review is None:
                    return candidate
                with guards.attempt():
                    # 核验也受本次运行的截止时间和取消信号约束。
                    with obs.span("answer.verify") as verification:
                        try:
                            decision = review(candidate)
                        except Exception:
                            if not obs.current.get() or obs.current.get().reason != "judge_error":
                                obs.failure("verification_error")
                            raise
                        obs.decision(decision)
                        verification.set_attribute("rw.verdict", decision.status)
                        if decision.status == "reject":
                            verification.set_status(obs.trace.StatusCode.ERROR)
                recorder = next((m for m in chain if isinstance(m, EventRecorder)), None)
                if recorder:
                    recorder.decision(run_id, "verification", decision.status, guards.model_calls)
                if decision.status == "pass":
                    return candidate
                if decision.status == "reject":
                    return finish("failed", "候选回答未通过业务核验")
                # 查询词或调用 ID 变化不代表进展，只比较缺项和真实证据集合。
                evidence = frozenset(collect_evidence(candidate, scope))
                missing = frozenset((issue.code, issue.message) for issue in decision.issues)
                # 同样的缺项和证据组合再次出现时停止，避免无效补查。
                if session:
                    evidence = (evidence, frozenset((k, v.citation.chunk_id) for k, v in session.saved.items()))
                if reflection:
                    evidence = (evidence, review.task.facts)
                guards.before_repair((missing, evidence))
                obs.trace.get_current_span().add_event("repair.started", {"rw.attempt": guards.repairs})
                if recorder:
                    recorder.decision(run_id, "repair", "started", guards.model_calls)
                if submissions:
                    messages[-1] = messages[-1].model_copy(update={
                        "content": review.state.feedback(decision, review.task, guards)})
                    continue
                # 候选答案已在轨迹中，紧接着追加程序反馈，下一轮由模型决定如何修正。
                messages.append(HumanMessage(name="verification_feedback",
                                             content=review.state.feedback(decision, review.task, guards)
                                             if quick else decision.model_dump_json()))
                continue  # 回到循环顶部重新检查预算和构建上下文，沿用同一组 guards。

            # 工具批次整体检查，底层检索重试单独计数。
            if execution and execution.reject_batch(response, messages, guards):
                continue
            if harness and harness.reject_batch(response, messages, guards):
                continue
            guards.check_batch(len(response.tool_calls))
            if (guards.policy.parallel_reads and len(response.tool_calls) > 1 and
                    all(c["name"] == "search_report_content" for c in response.tool_calls)):
                from .parallel import read_pair
                for start in range(0, len(response.tool_calls), 2):
                    pair = response.tool_calls[start:start + 2]
                    with read_pair(pair, scope, search_service, guards):
                        _execute_tool_calls(response.model_copy(update={"tool_calls": pair}), by_name,
                                            messages, guards, chain, run_id, guards.model_calls)
            else:
                _execute_tool_calls(response, by_name, messages, guards, chain, run_id, guards.model_calls)
            if (getattr(type(review), "registered_answer", None)
                    and any(c["name"] == "search_report_content" for c in response.tool_calls)):
                calls = response.tool_calls
                reason = ("degraded" if guards.missing_channels else
                          row_permission(guards.policy.row_delivery, calls, messages[-len(calls):]))
                raw = review.registered_answer(finish("running", None), company_names,
                                               allow=reason in {"auto", "authorized"})
                row_event = dict(round=guards.model_calls, mode=guards.policy.row_delivery,
                                 permission=reason, candidate=bool(raw))
                review.row_decisions.append(row_event)
                if raw:
                    messages.append(AIMessage(content=raw))
                    proposal = finish("completed", "结构化行核验", raw)
                    with guards.attempt():
                        verdict = review(proposal)
                    guards.check()
                    recorder = next((m for m in chain if isinstance(m, EventRecorder)), None)
                    if recorder:
                        recorder.decision(run_id, "verification", verdict.status, guards.model_calls)
                    row_event["verdict"] = verdict.status
                    if verdict.status == "pass":
                        return proposal
                    if verdict.status == "reject":
                        return finish("failed", "结构化行未通过核验")
                    review.state.route = "fallback"
                    messages.append(HumanMessage(name="verification_feedback",
                                                 content=review.state.feedback(verdict, review.task, guards)))
    except RunStopped as stopped:
        return finish(stopped.status, str(stopped))
    except TimeoutError:
        return finish("timed_out", "运行或调用超时")
    except Exception:
        return finish("failed", "模型或工具调用失败，未能生成候选答案")
