"""单轮执行预算与工作记忆。原始工具消息仍由核验器持有。"""
import json

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool

from reportweave.agent.tools.contracts import SearchReportResult, ToolError
from .guards import RunStopped
from .spend import current


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def initial_budget(task):
    sources = {(f.stock_code, f.report_year or f.year) for f in task.facts}
    if task.answer_mode == "open" or task.semantic_requirements:
        return 8, 12
    if len(sources) > 1:
        return 6, 10
    return (4, 5) if len(task.facts) > 1 else (3, 3)


class RunHarness:
    def __init__(self, review, guards):
        self.review = review
        self.models, self.tools = initial_budget(review.task)
        self.complex = self.models >= 6
        self.models = min(self.models, guards.context.max_model_calls)
        self.tools = min(self.tools, guards.context.max_tool_calls)
        self.cursor = self.last_progress = self.verified = 0
        self.replanned = False
        self.seen, self.recent = set(), []
        self.note = ""
        self.artifacts = {}
        self.views = {}
        self.offload = guards.policy.mode == "offload"
        self.guided = guards.policy.mode == "guided"
        self.resolved = set()
        self.revisions = 0

    def write_note(self, note: str) -> str:
        """可选，覆盖本轮探索备忘，最多240字，仅供规划，不作为证据。"""
        self.note = note[:240]
        return "已记录前240字"

    def read_artifact(self, artifact_id: str, chunk_ids: list[str]) -> str:
        """按回执编号和块 ID 读取本轮原文，一次最多两块。"""
        hits = self.artifacts.get(artifact_id, {})
        if not 1 <= len(chunk_ids) <= 2 or not all(k in hits for k in chunk_ids):
            return "请使用本轮同一回执中的一至两个块 ID"
        return compact({"original": [hits[k].model_dump(mode="json", exclude_none=True) for k in chunk_ids]})

    def _archive(self, index, msg, hits):
        key = f"r{len(self.artifacts)+1}"
        self.artifacts[key] = {h.chunk_id: h for h in hits}
        items = []
        for rank, h in enumerate(hits):
            n = 560 if rank < 3 else 180
            row = dict(chunk_id=h.chunk_id, usage=h.usage, pages=sorted({s.pdf_page for s in h.sources}),
                       text=h.text[:n], truncated=len(h.text) > n)
            if h.row_evidence:
                row["row_evidence"] = h.row_evidence.model_dump(mode="json", exclude={"source"})
            for attr in ("table_title", "unit", "currency", "section_path"):
                if value := getattr(h, attr):
                    row[attr] = value
            items.append(row)
        content = compact(dict(artifact_id=key, document_version_id=hits[0].document_version_id, items=items))
        self.views[index] = msg.model_copy(update={"content": content})

    def observe(self, messages, guards, counter):
        calls = {}
        for i in range(self.cursor, len(messages)):
            m = messages[i]
            if isinstance(m, AIMessage):
                calls = {c["id"]: c for c in m.tool_calls}
            if not isinstance(m, ToolMessage) or m.status == "error":
                continue
            call = calls.get(m.tool_call_id, {})
            if call.get("name") != "search_report_content":
                continue
            hits = SearchReportResult.model_validate_json(m.content).hits
            before = len(self.seen)
            self.seen.update((h.document_version_id, h.chunk_id) for h in hits if h.usage == "evidence")
            args = call["args"]
            self.recent.append([args.get("stock_code"), args.get("report_year"), len(self.seen)-before])
            if len(self.seen) > before:
                self.last_progress = guards.model_calls
            if self.offload and hits and counter.count_request([m], []) > 2000:
                self._archive(i, m, hits)
        self.cursor = len(messages)
        count = len(self.review.state.verified)
        if count > self.verified:
            self.last_progress = guards.model_calls
        self.verified = count

    def prepare(self, messages, guards, tools, counter, window=0, *, choices=None):
        prior, before, verified = self.last_progress, len(self.seen), self.verified
        self.observe(messages, guards, counter)
        g, state = guards, self.review.state
        if self.guided:
            # New chunks for the same unresolved goal are weak progress. Allow
            # evidence discovery on open tasks, without rewarding repeated hits.
            covered = set(choices or {}) | set(state.verified)
            revised = len(self.review.reflection.revisions) if self.review.reflection else 0
            progress = (covered - self.resolved or revised > self.revisions or self.verified > verified
                        or (len(self.seen)>before and (not before or self.review.task.answer_mode=="open")))
            self.last_progress = g.model_calls if progress else prior
            self.resolved, self.revisions = covered, revised
        old = self.models, self.tools
        # 为核验反馈留一次修复机会。无新增证据时不反复续期。
        if (self.last_progress and g.model_calls - self.last_progress <= 1
                and (g.model_calls + 1 >= self.models or g.tool_calls >= self.tools)):
            self.models = min(g.context.max_model_calls, self.models + 2)
            self.tools = min(g.context.max_tool_calls, self.tools + 4)
            self.last_progress = 0
        meter = current.get()
        # 已有回执时，若不足以容纳探索和交付两个完整窗口，提前转交付。
        reserve = bool(meter and window and g.tool_calls and
                       meter.tokens + 2 * window > meter.policy.max_total_tokens)
        final = reserve or g.model_calls + 1 >= self.models or g.tool_calls >= self.tools
        active = list(tools)
        if self.complex and not self.guided:
            active.append(StructuredTool.from_function(self.write_note))
        if self.artifacts:
            active.append(StructuredTool.from_function(self.read_artifact))
        state.harness.append(dict(models=self.models, tools=self.tools, extended=old != (self.models, self.tools),
                                  final=final, token_reserve=reserve, evidence=len(self.seen), offloaded=len(self.views),
                                  tokens=meter.tokens if meter else None))
        info = dict(剩余推理含本次=1 if final else self.models-g.model_calls, 剩余工具=0 if final else self.tools-g.tool_calls,
                    目标=sorted(self.review.task.active_goals), 已核验=sorted(state.verified),
                    上次核验问题=state.conflicts, 近期检索公司年度新增证据=self.recent[-5:])
        if meter:
            info["剩余累计Token"] = max(0, meter.policy.max_total_tokens - meter.tokens)
        if self.guided:
            info["有效绑定或候选目标"] = sorted(self.resolved)
            info["推理和工具硬上限"] = [g.context.max_model_calls, g.context.max_tool_calls]
        if self.note:
            info["自主备忘非证据"] = self.note
        hint = "本次仅交付，缺证据请明确说明。" if final else "可自行选择工具或直接交付，避免重复检索。"
        return ([self.views.get(i, m) for i, m in enumerate(messages)], [] if final else active,
                "本轮工作记忆" + compact(info) + hint)

    def reject_batch(self, response, messages, guards):
        if self.review.state.harness[-1]["final"]:
            raise RunStopped("budget_exhausted", "交付轮不能再执行工具")
        remaining = self.tools - guards.tool_calls
        if len(response.tool_calls) <= remaining:
            return False
        if self.replanned or guards.model_calls >= self.models:
            raise RunStopped("budget_exhausted", "重规划后批次仍超过预算")
        self.replanned = True
        self.review.state.harness[-1]["replan"] = len(response.tool_calls)
        error = ToolError(code="invalid_input", message=f"整批未执行，最多还可调用{remaining}次，请缩小批次或交付。")
        for call in response.tool_calls:
            messages.append(ToolMessage(content=error.model_dump_json(), status="error", tool_call_id=call["id"]))
        return True
