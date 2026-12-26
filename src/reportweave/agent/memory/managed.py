"""请求级记忆视图。持久状态只来自已提交轮次，不在不同请求间共享。"""
import json
import logging
import re
from typing import Literal

from langchain_core.tools import StructuredTool

from reportweave.agent.memory.session import FocusItem, TurnMemory, bounded_history

log = logging.getLogger(__name__)


def ordinal(text):
    match = re.search(r"第\s*([0-9]{1,6}|[一二三四五六七八九十])\s*(?:轮|次|条)", text)
    if match:
        value = match[1]
        return int(value) if value.isdecimal() else "〇一二三四五六七八九十".index(value)


class ManagedHistory:
    """对授权历史选择最近焦点、语义匹配和两个用户约定。"""

    def __init__(self, snapshot, authorized, encode, rank, question, *, view=None, archive=None, summarize=None, lifecycle=None,
                 retrieval="dense", candidates=None, history_search="full"):
        from .provenance import HistoryTrace
        self.trace = HistoryTrace(self)
        self.retrieval, self.candidates = retrieval, candidates
        self.history_search = history_search
        self._ranked = {}
        self.lifecycle = lifecycle
        self.view, self.archive, self.summarize = view, archive, summarize
        self.rich = bool(view and view.rich)
        self.question = question
        self.encode, self.rank = encode, rank
        self.pending = None
        self.used = set()
        self.order = {t.run_id: t.memory.number if t.memory else i for i, t in enumerate(snapshot, 1)}
        self.number = max(self.order.values(), default=0) + 1
        # 被撤销的来源即使其撤销消息后来不可见，也不能重新激活。
        removed = {t.memory.removed for t in snapshot if t.memory and t.memory.removed}
        retired = {t.memory.removed for t in snapshot if t.memory and t.memory.retire}
        self.available = {t.run_id: t for t in authorized if t.run_id not in retired}
        if lifecycle:
            self.available = {r:t for r,t in self.available.items() if lifecycle.valid(t)}
        pins = [r for r,t in self.available.items()
                if r not in removed and t.memory and t.memory.quote and t.memory.quote in t.question]
        self.core = {self.order[r]: r for r in pins[-2:]}
        self.allow_search = False
        self.inputs = None
        self.focus = None
        self.basis_choice = None
        if self.rich and lifecycle and lifecycle.scoped:
            from .focus import FocusSelection
            self.focus = FocusSelection(snapshot, self.available, lifecycle)

    def _recall(self, **criteria):
        # 只将快照之前的授权档案补入本次请求，不能改变最新轮次或恢复核心槽。
        hits = []
        for t in self.archive(**criteria):
            if self.lifecycle and not self.lifecycle.valid(t):
                continue
            if t.memory and 0 < t.memory.number < self.number:
                self.available[t.run_id] = t
                self.order[t.run_id] = t.memory.number
                hits.append(t.run_id)
        return hits

    def locate(self, number):
        if self.archive and self.rich:
            return self._recall(number=number)
        return [r for r in self.available if self.order[r] == number]

    def lookup(self, query):
        if not self.available and not (self.rich and self.archive):
            return []
        try:
            vector = self.encode(query)
        except Exception:
            log.warning("会话向量不可用，尝试关键词召回")
            vector = None
        try:
            if self.retrieval != "dense":
                from .retrieval import POOL, fuse, lexical
                if self.candidates:
                    blocked = self.lifecycle.blocked if self.lifecycle else set()
                    dense,sparse,rows = self.candidates(query, vector, blocked)
                    pool = {}
                    for t in rows:
                        if not t.memory or t.memory.number >= self.number:
                            continue
                        if self.lifecycle and not self.lifecycle.valid(t):
                            continue
                        self.order[t.run_id] = t.memory.number
                        self.available[t.run_id] = pool[t.run_id] = t
                    dense = [r for r in dense if r in pool]
                    sparse = [r for r in sparse if r in pool]
                else:
                    pool = self.available
                    dense = [r for r in self.rank(pool,vector) if r in pool][:POOL] if vector else []
                    sparse = lexical(query, ((r,t.question,t.answer) for r,t in
                                               sorted(pool.items(),key=lambda x:-self.order[x[0]])))
                ids = fuse(pool,dense,sparse,self.retrieval,self.number)
                self.trace.ranking(dense,sparse,ids)
                return ids
            if not vector:
                return []
            if self.rich and self.archive:
                ids = self._recall(vector=vector)
            else:
                ids = [r for r in self.rank(self.available,vector) if r in self.available][:5]
            self.trace.ranking(ids, [], ids)
            return ids
        except Exception:
            log.warning("历史检索失败，保留焦点与核心约定",exc_info=False)
            self.trace.data["failed"] = True
            return []

    def select(self, independent):
        ref = ordinal(self.question)
        if self.focus:
            self.focus.select(self.question, ref, independent)
        if self.basis_choice is not None:
            # 成对投影在两种输入模式下共享。隐藏无关主线和目录，避免绑定第三个对象。
            self.focus.requested = set()
            self.focus.unresolved = not self.basis_choice.basis
            self.allow_search = self.number > 1
            self.used.update(self.basis_choice.rows)
            return self.view.render(self, None, list(self.basis_choice.rows), None)
        if self.inputs:
            # 自动注入与工具可用性分开。显式轮号仍可直达，禁止按过滤后的列表重新编号。
            self.allow_search = self.number > 1
            return self.view.render(self, None, self.locate(ref) if ref else [], ref)
        if self.view:
            self.allow_search = bool(self.rich and self.number > 1 and (ref or not independent))
            recent, matches = None, []
            if ref is not None:
                matches = self.locate(ref)
            elif self.focus and self.focus.requested is not None:
                # 指向已确定时，不提前暴露其他匹配。显式搜索、按轮回读仍受原鉴权约束。
                matches = self.focus.ids()
                recent = matches[-1] if matches else None
            elif not independent:
                recent = max(self.available, key=self.order.get, default=None)
                self.allow_search |= len(self.available) > 1
                if self.allow_search:
                    matches = self.lookup(self.question)[:3]
                    if self.retrieval == "selective" and matches:
                        ranks = self.trace.data["lookups"][-1]
                        agree = ranks["dense"][:1] == ranks["lexical"][:1]
                        matches = matches[:1 if agree else 2]
                        if agree:
                            recent = None
            return self.view.render(self, recent, matches, ref)
        chosen = set(self.core.values())
        if ref is not None:
            chosen.update(r for r in self.available if self.order[r] == ref)
        elif not independent and self.available:
            chosen.add(next(reversed(self.available)))
            self.allow_search = len(self.available) > 1
            if self.allow_search:
                chosen.update(self.lookup(self.question)[:3])
        result = []
        for rid, turn in self.available.items():
            if rid not in chosen:
                continue
            meta = turn.memory
            pin = rid in self.core.values()
            prefix = f"第{self.order[rid]}轮"
            focus = meta.focus if meta else ""
            if pin:
                question = prefix + "常驻约定：" + meta.quote
                if ref == self.order[rid]:
                    question += " 原问：" + turn.question
            else:
                question = prefix + "：" + turn.question
            answer = ("任务焦点：" + focus) if focus else ("只用于理解约定。" if pin else turn.answer)
            # 已移出的历史摘录即使被召回也只占普通预算。
            if not pin and meta and meta.quote:
                meta = meta.model_copy(update={"quote": ""})
            result.append(turn.model_copy(update=dict(question=question, answer=answer, memory=meta)))
        return bounded_history(result)

    def _show(self, method, hits):
        """短问题也可能包含业务内容。所有实际返回的来源都继承，未展开的候选不继承。"""
        self.used.update(hits)
        self.trace.receipt(method, hits)
        if self.lifecycle:
            self.lifecycle.visible.update(self.order[r] for r in hits)

    def _page(self, query, offset):
        """排名仅在当前请求内复用，每次展开仍核对原始轮号、授权范围和生命周期。"""
        query = query.strip()
        if not query or not 0 <= offset < 5:
            self._show("search", [])
            return "[]"
        if query not in self._ranked:
            self._ranked[query] = tuple(self.lookup(query)[:5])
        ranked = self._ranked[query]
        for i in range(offset, len(ranked)):
            rid = ranked[i]
            n = self.order[rid]
            if rid not in self.locate(n):
                continue
            row = self.available[rid]
            if self.lifecycle and not self.lifecycle.valid(row):
                continue
            self._show("search", [rid])
            return json.dumps([dict(turn=n, question=row.question[:160], truncated=len(row.question)>160,
                                    next=i+1 if i+1<len(ranked) else None)], ensure_ascii=False)
        self._show("search", [])
        return "[]"

    def tools(self, edit, target=0):
        # 显式指令兜底。只信任当前仍可见的编辑目标，避免历史中的旧指令触发工具。
        explicit = any(word in self.question for word in ("记住", "忘记", "请记下"))
        edit = explicit or (edit and (self.lifecycle is not None or not target or target in self.core))

        if self.history_search == "progressive" and self.rich:
            def search_conversation_history(query: str, offset: int = 0) -> str:
                """每次定位一条历史问题。命中后需要回答、金额或完整条件时用 read_conversation_turn。
                未命中可用相同 query 和返回的 next 作为 offset 继续，空数组或 next 为空时结束。
                已知轮号直接回读。历史不能作为年报证据。"""
                return self._page(query, offset)
        else:
            def search_conversation_history(query: str) -> str:
                """查找当前会话以前的约定与讨论对象。不能作为财务证据。"""
                hits = self.lookup(query)
                self._show("search", hits)
                if self.rich:
                    return json.dumps([dict(turn=self.order[r], question=self.available[r].question[:240],
                                            preview=self.view.preview(self.available[r])) for r in hits],
                                      ensure_ascii=False)
                return json.dumps([dict(turn=self.order[r], question=self.available[r].question)
                                   for r in hits], ensure_ascii=False)

        def read_conversation_turn(turn: int, offset: int = 0) -> str:
            """按历史轮号回读问答原文。摘要不确定或缺少条件时使用。next 为下一页偏移。不可作为年报证据。"""
            rows = self.locate(turn)
            self._show("read", rows[:1] if offset >= 0 else [])
            if not rows or offset < 0:
                return "未找到可见轮次。"
            rid = rows[0]
            source = self.available[rid]
            body = "用户：" + source.question + "\n历史回答：" + source.answer
            end = offset + 1600
            return json.dumps(dict(turn=turn, original=body[offset:end], next=end if end < len(body) else None),
                              ensure_ascii=False)

        def edit_core_memory(action: Literal["pin", "replace", "forget", "unpin"],
                             quote: str = "", old_turn: int = 0) -> str:
            """维护两个常驻约定。长期约定用 pin，纠正用 replace，撤销用 forget，移回档案用 unpin。
            pin/replace 逐字摘录本轮约定到 quote，限80字。除 pin 外指定常驻原轮号 old_turn。
            满时 pin 可指定 old_turn 将旧约定移回档案。每轮一次，可与年报查询并行。"""
            old = self.core.get(old_turn)
            if self.pending:
                return "本轮已有待提交的编辑。"
            if (action != "pin" or (old_turn and len(self.core) >= 2)) and not old:
                return "请指定当前可见的常驻轮号。"
            if action in ("replace", "forget") and target != old_turn:
                # 重建已撤销的约定不能覆盖仍然有效的另一个槽位。
                if action == "replace" and not target and len(self.core) < 2:
                    action, old = "pin", None
                else:
                    return "修改目标未得到确认，已保留原约定。"
            if action == "pin" and len(self.core) < 2:
                old = None
            if action in ("pin", "replace"):
                if quote.strip() and quote not in self.question and len(self.question) <= 80:
                    # 摘录被改写时仅接受完整的短原问，绝不存模型自拟内容。
                    quote = self.question
                if not quote.strip() or quote not in self.question or len(quote) > 80:
                    return "请逐字摘录本轮用户约定，限80字。"
                if not old and len(self.core) >= 2:
                    return "常驻已满，请指定要移回档案的轮次。"
            else:
                quote = ""
            self.pending = (action, old, quote)
            return "本轮成功交付后生效。"

        functions = []
        if self.allow_search:
            functions.append(search_conversation_history)
            if self.rich:
                functions.append(read_conversation_turn)
        if self.lifecycle:
            return tuple(StructuredTool.from_function(fn) for fn in functions) + self.lifecycle.tools(edit, target)
        if edit:
            functions.append(edit_core_memory)
        return tuple(StructuredTool.from_function(fn) for fn in functions)

    def attach(self, turn, delivery, scope):
        """将焦点、原文摘录和向量附到当前轮次，与回答一起原子提交。"""
        codes = {r.document_version_id: r.stock_code for r in scope.reports}
        parts = [f"{codes[f.citation.document_version_id]} {f.year}年 {f.basis or ''}{f.metric}"
                 for f in getattr(delivery, "facts", ())]
        focus = "；".join(dict.fromkeys(parts))[:512]
        action, old, quote = self.pending or ("", None, "")
        facts = getattr(delivery, "facts", ())
        single = None
        # 一次交付可能含历史参照项。只有当前用户明确点名的唯一指标才可成为追问焦点。
        if len(facts) > 1:
            facts = [f for f in facts if f.metric in turn.question]
        if len(facts) == 1 and not getattr(delivery, "pending_review", ()):
            fact = facts[0]
            single = (codes[fact.citation.document_version_id], fact.year, fact.metric, fact.basis)
        from reportweave.agent.memory.layers import digest
        summary = ""
        if self.view and self.view.mode == "semantic" and not getattr(delivery, "pending_review", ()):
            summary = digest(turn, self.summarize)
        targets = ()
        delivered = getattr(delivery, "facts", ())
        if self.inputs and len(delivered) > 8:
            # 超界整组回读，不能让兼容字段把多目标降成唯一目标。
            single = None
        if self.inputs and not getattr(delivery, "pending_review", ()) and len(delivered) <= 8:
            years = {r.document_version_id: r.report_year for r in scope.reports}
            targets = tuple(FocusItem(code=codes[f.citation.document_version_id], year=f.year,
                                      metric=f.metric, basis=f.basis, unit=f.unit,
                                      report_year=years[f.citation.document_version_id]) for f in delivered)
        meta = TurnMemory(number=self.number, summary=summary, focus=focus, targets=targets, single_fact=single, quote=quote, removed=old,
                          retire=action in ("replace", "forget"))
        if self.lifecycle:
            meta = self.lifecycle.finish(turn, meta, delivery, codes)
        try:
            text = turn.question + " " + focus
            if self.rich:
                text += " " + (summary or self.view.preview(turn))
            vector = self.encode(text)
        except Exception:
            log.warning("会话向量写入不可用，仅保留历史原文和焦点")
            vector = None
        return turn.model_copy(update=dict(memory=meta, memory_vector=vector))
