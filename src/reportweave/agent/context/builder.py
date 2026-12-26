"""为下一次模型调用构建独立输入视图，保留原始运行轨迹。"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from pydantic import ValidationError

from reportweave.agent.context.budget import BudgetReport, ContextBudget, TokenCounter, measure_budget
from reportweave.agent.context.allocation import projected
from reportweave.agent.tools.contracts import SearchReportResult

EvidenceKey = tuple[str, str]  # 文档版本和块 ID 共同标识证据。


@dataclass(frozen=True)
class MessageGroup:
    messages: tuple[BaseMessage, ...]
    evidence: frozenset[EvidenceKey] = frozenset()


@dataclass(frozen=True)
class ContextBuildResult:
    messages: tuple[BaseMessage, ...]
    budget: BudgetReport
    original_tokens: int
    removed_groups: int
    deduplicated_hits: int
    history_indices: tuple[int, ...] = ()


def _search_result(message: ToolMessage) -> SearchReportResult | None:
    # 无法确认格式时保留原回执，包括错误信息，不猜测或截断文本。
    if not isinstance(message.content, str) or message.status == "error":
        return None
    try:
        return SearchReportResult.model_validate_json(message.content)
    except ValidationError:
        return None


def _group_messages(messages: Sequence[BaseMessage], aliases=None) -> list[MessageGroup]:
    """解析本轮历史。一个 AI 请求及其所有回执必须完整，允许回执乱序。"""
    groups = []
    i = 0
    while i < len(messages):
        start = i
        request = messages[i]
        # 应用反馈与未交付的候选答案成组保留，不混入跨轮会话。
        if (isinstance(request, AIMessage) and not request.tool_calls and not request.invalid_tool_calls
                and i + 1 < len(messages) and isinstance(messages[i + 1], HumanMessage)
                and messages[i + 1].name == "verification_feedback"):
            groups.append(MessageGroup(tuple(messages[i:i + 2])))
            i += 2
            continue
        if not isinstance(request, AIMessage) or not request.tool_calls or request.invalid_tool_calls:
            raise ValueError("工具交互必须从有效的 AIMessage 请求开始")
        pending = {}
        for call in request.tool_calls:
            key = call.get("id")
            if not key or not key.strip() or key in pending:
                raise ValueError("同轮工具调用 ID 为空或重复")
            pending[key] = call["name"]
        i += 1
        evidence = set()
        while pending:
            if i == len(messages) or not isinstance(messages[i], ToolMessage):
                raise ValueError("缺少工具回执")
            reply = messages[i]
            name = pending.pop(reply.tool_call_id, None)
            if name is None or (reply.name and reply.name != name):
                raise ValueError("工具回执与请求不匹配")
            if name == "search_report_content" and (result := _search_result(reply)):
                evidence.update((h.document_version_id, h.chunk_id) for h in result.hits)
            elif name == "search_report_content" and aliases:
                evidence.update(aliases[r["ref"]] for r in projected(reply)
                                if isinstance(r.get("ref"), str) and r["ref"] in aliases)
            i += 1
        groups.append(MessageGroup(tuple(messages[start:i]), frozenset(evidence)))
    return groups


def _compact_tool_results(groups: Sequence[MessageGroup], aliases=None) -> tuple[list[BaseMessage], int]:
    """每个候选视图重新建立引用，避免引用已经被裁掉的早期块。"""
    seen = set()
    output = []
    duplicates = 0
    for group in groups:
        request, *replies = group.messages
        if not request.tool_calls:
            output.extend(group.messages)
            continue
        names = {c["id"]: c["name"] for c in request.tool_calls}
        output.append(request)
        for reply in replies:
            result = _search_result(reply) if names[reply.tool_call_id] == "search_report_content" else None
            if result is None:
                if aliases and names[reply.tool_call_id] == "search_report_content" and (rows := projected(reply)):
                    compact = []
                    for row in rows:
                        ref = row.get("ref")
                        if isinstance(ref, str) and ref in aliases:
                            key = (ref, json.dumps(row, sort_keys=True, ensure_ascii=False))
                            if key in seen:
                                compact.append({"duplicate_of":ref})
                                duplicates += 1
                                continue
                            seen.add(key)
                        compact.append(row)
                    reply = reply.model_copy(update={"content":json.dumps({"evidence_view":compact},
                                                    ensure_ascii=False,separators=(",",":"))})
                output.append(reply)
                continue
            hits = []
            for hit in result.hits:
                # 同一 ID 若正文、口径或出处不同，保留两份，不能静默覆盖。
                signature = hit.model_dump_json()
                if signature in seen:
                    hits.append(dict(duplicate_of=dict(document_version_id=hit.document_version_id,
                                                       chunk_id=hit.chunk_id)))
                    duplicates += 1
                else:
                    seen.add(signature)
                    data = hit.model_dump(mode="json", exclude_none=True)
                    for field in ("header_cells", "section_path"):
                        if not data[field]:
                            del data[field]
                    # 几何位置和父块哈希保留在原始工具轨迹，模型只需读取年份、金额、口径。
                    if row := data.get("row_evidence"):
                        row.pop("source", None)
                        row.pop("parent_chunk_id", None)
                    for source in data["sources"]:
                        source.pop("bbox", None)
                    hits.append(data)
            text = json.dumps({"hits": hits}, ensure_ascii=False, separators=(",", ":"))
            output.append(reply.model_copy(update={"content": text}))
    return output, duplicates


def build_context(
    messages: Sequence[BaseMessage],
    *,
    budget: ContextBudget,
    counter: TokenCounter,
    tools: Sequence[BaseTool] = (),
    history: Sequence[tuple[HumanMessage, AIMessage]] = (),
    pinned_evidence: frozenset[EvidenceKey] = frozenset(),
    expected_growth: int = 0,
    aliases: Mapping[str, EvidenceKey] | None = None,
    trigger: float = 1.,
    history_share: float | None = None,
) -> ContextBuildResult:
    """messages 为本次运行。history 仅接收应用层已复核授权的历史问答对。"""
    offset = int(bool(messages) and isinstance(messages[0], SystemMessage))
    if len(messages) <= offset or not isinstance(messages[offset], HumanMessage):
        raise ValueError("需要当前用户问题")
    for question, answer in history:
        if (not isinstance(question, HumanMessage) or not isinstance(answer, AIMessage)
                or answer.tool_calls or answer.invalid_tool_calls):
            raise ValueError("历史只接受已完成的用户问答对")
    groups = _group_messages(messages[offset + 1:], aliases)
    required = set(pinned_evidence)
    protected = set()
    for i in reversed(range(len(groups))):
        if not groups[i].messages[0].tool_calls:
            protected.add(i)
            break
    # 优先从最近的完整交互满足关键证据要求，同一块只需保护一份。
    for i in reversed(range(len(groups))):
        if i == len(groups) - 1 or required.intersection(groups[i].evidence):
            protected.add(i)
            required.difference_update(groups[i].evidence)
    if required:
        raise ValueError("指定的关键证据不在本次工具结果中")

    def assemble(turns, selected, compact):
        prefix = [*messages[:offset], *(m for pair in turns for m in pair), messages[offset]]
        if compact:
            body, duplicates = _compact_tool_results(selected, aliases)
        else:
            body = [m for group in selected for m in group.messages]
            duplicates = 0
        view = prefix + body
        report = measure_budget(view, budget=budget, counter=counter, tools=tools,
                                expected_growth=expected_growth)
        return view, report, duplicates

    view, report, duplicates = assemble(history, groups, False)
    original = report.used_tokens
    total = len(history) + len(groups)
    # 预测压力只触发无损信息精简，不单独触发历史淘汰。
    if report.used_tokens + expected_growth >= trigger * report.max_input_tokens:
        compact = assemble(history, groups, True)
        if compact[1].used_tokens < original:
            view, report, duplicates = compact

    # 优先移除旧会话，再移除无证据的旧交互，最后才移除未固定的证据组。
    kept = list(range(len(groups)))
    turns = list(history)
    candidates = sorted(set(kept) - protected, key=lambda i: (bool(groups[i].evidence), i))
    while report.overflow_tokens and (turns or candidates):
        removable = next((i for i, pair in enumerate(turns) if pair[0].name != "core_memory"), None)
        # Share capacity until actual overflow. Preserve recent history within its soft allocation.
        keep_recent = (history_share is not None and removable is not None and candidates
                       and counter.count_request([m for pair in turns for m in pair], []) <=
                       history_share * report.max_input_tokens)
        if removable is not None and not keep_recent:
            turns.pop(removable)
        elif not candidates:
            break
        else:
            kept.remove(candidates.pop(0))
        selected = [groups[i] for i in kept]
        view, report, duplicates = assemble(turns, selected, True)
        # 部分目标模型的模板可能让精简视图反而变长，避免误判必需内容超限。
        if report.overflow_tokens:
            raw = assemble(turns, selected, False)
            if raw[1].used_tokens < report.used_tokens:
                view, report, duplicates = raw

    report.require_fit()
    # Record positions before deep copying. Distinct turns can have identical text.
    retained = {id(pair) for pair in turns}
    positions = tuple(i for i, pair in enumerate(history) if id(pair) in retained)
    return ContextBuildResult(tuple(m.model_copy(deep=True) for m in view), report,
                              original, total - len(turns) - len(kept), duplicates, positions)
