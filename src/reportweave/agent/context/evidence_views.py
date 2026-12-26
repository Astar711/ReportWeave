"""按轮生成可逆的模型视图。原始回执、核验输入和已保存事实保持不变。"""
import json
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool

from .allocation import projected


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def excerpt(text, terms, limit=240):
    """保留连续原文，优先覆盖查询短语，短段落不作改写。"""
    if len(text) <= limit:
        return text
    positions = [text.find(t) for t in terms if len(t) > 1 and t in text]
    start = max(0, min(positions, default=0) - limit // 4)
    start = min(start, len(text) - limit)
    return text[start:start + limit]


class EvidenceViews:
    """引用只能从本轮 EvidenceSession 解析。权限复核由工具调用外层中间件负责。"""

    def __init__(self, mode, session, counter):
        self.mode = mode
        self.session = session
        self.counter = counter
        self.exposed = set()
        self.events = []
        self.reader = StructuredTool.from_function(self.read_evidence)

    def read_evidence(self, refs: list[str], offset: int = 0) -> str:
        """按本轮短编号回读1至4块原文。offset 为字符起点，续读时用 next。定位索引和摘要不能作引文。"""
        if not 1 <= len(refs) <= 4 or len(set(refs)) != len(refs) or offset < 0:
            raise ValueError("回读参数无效")
        items = []
        allowed = {r.document_version_id for r in self.session.scope.reports}
        for ref in refs:
            key = self.session.refs.get(ref)
            hit = self.session.hits.get(key)
            if (ref not in self.exposed or not hit or key[0] not in allowed or hit.usage != "evidence"
                    or (hit.document_version_id, hit.chunk_id) != key or offset >= len(hit.text)):
                raise ValueError("本轮无可回读的原文")
            end = min(len(hit.text), offset + 2400)
            items.append(dict(ref=ref, pages=sorted({s.pdf_page for s in hit.sources}),
                              text=hit.text[offset:end], offset=offset, next=end if end < len(hit.text) else None))
        return encode({"original": items})

    def _size(self, reply):
        size = getattr(self.counter, "size", None)
        return size(reply.content) if size else self.counter.count_request([reply], [])

    def _memory(self, review, choices, searches):
        """只重建当前工作进度，不把历史检索或候选升级为已核验事实。"""
        saved = self.session.saved
        pending = [f.id for f in review.task.facts if f.id not in saved and f.id not in choices]
        recent = [[a.get("stock_code"), a.get("report_year"), str(a.get("query", ""))[:48]]
                  for a in searches[-4:]]
        return "本轮工作记忆（非证据）" + encode(dict(
            无候选=pending[:20], 已保存=list(saved)[:20], 待核对多候选=[k for k,v in choices.items() if len(v)>1][:20],
            核验问题=list(review.state.conflicts)[:5], 近期检索=recent))

    def prepare(self, messages, review, choices, budget, allocation, final):
        calls, searches, batches, receipts = {}, [], 0, []
        for i, msg in enumerate(messages):
            if isinstance(msg, AIMessage):
                calls = {c["id"]: c["args"] for c in msg.tool_calls if c["name"] == "search_report_content"}
                if calls:
                    batches += 1
            elif isinstance(msg, ToolMessage) and msg.name == "search_report_content" and msg.tool_call_id in calls:
                rows = projected(msg)
                if rows:
                    args = calls[msg.tool_call_id]
                    searches.append(args)
                    receipts.append((i, rows, args, batches, self._size(msg)))
        full = sum(r[-1] for r in receipts)
        pressure = allocation.pressure or full + allocation.forecast >= .65 * budget.max_input_tokens
        protected = {row[0] for candidates in choices.values() for row in candidates}
        protected.update(self.session.keys.get((f.citation.document_version_id, f.citation.chunk_id))
                         for f in self.session.saved.values())
        out = list(messages)
        saved = extracts = indexes = 0
        for i, rows, args, batch, size in receipts:
            old = batch < batches
            layered = self.mode != "offload"
            # P0 按单回执大小卸载。P1 另考虑重发成本和整批增长压力。
            if size <= 2000 and not (layered and (pressure or old and size >= 700)):
                continue
            reduced, handles = [], {}
            for rank, row in enumerate(rows):
                ref = row.get("ref")
                text = row.get("text", "")
                if (ref not in self.session.refs or ref in protected or row.get("row_evidence")
                        or not text or final):
                    reduced.append(row)
                    continue
                # 第一次看到的高排名证据保留原文；后续降级为原句或仅可回读的索引。
                if layered and not old and rank < 2 and len(text) <= 1200:
                    reduced.append(row)
                    continue
                index = dict(ref=ref, pages=row.get("pages"), section=row.get("section_path", [])[-2:],
                             preview=text[:36], level="index")
                if layered and (rank < 3 or not old and not pressure):
                    terms = str(args.get("query","")).split()
                    if len(text) <= 240:
                        reduced.append(row)
                        continue
                    index.pop("preview")
                    index.update(level="excerpt", text=excerpt(text, terms))
                reduced.append(index)
                handles[ref] = index["level"]
            if not handles:
                continue
            candidate = messages[i].model_copy(update={"content": encode({"evidence_view": reduced})})
            gain = size - self._size(candidate)
            if gain < 64:
                continue
            out[i] = candidate
            self.exposed.update(handles)
            saved += gain
            extracts += sum(v == "excerpt" for v in handles.values())
            indexes += sum(v == "index" for v in handles.values())
        memo = ""
        if self.mode == "working" and (saved or batches > 1 or review.state.conflicts):
            memo = self._memory(review, choices, searches)
        self.events.append(dict(mode=self.mode, raw=full, reduced_by=saved, excerpts=extracts,
                                indexes=indexes, pressure=pressure, memo=bool(memo)))
        return out, memo
