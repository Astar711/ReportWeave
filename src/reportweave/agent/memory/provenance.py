"""Track candidate, message and citation identities without logging private history text."""
import json

from langchain_core.messages import ToolMessage


class HistoryTrace:
    def __init__(self, owner):
        self.owner = owner
        self.data = dict(lookups=[], selected=[], qu=[], agent=[], declared=[], cited=[])
        self.selected = ()
        self.seen = set()
        self.extra = set()

    def numbers(self, ids):
        return [self.owner.order[r] for r in ids if r in self.owner.order]

    def ranking(self, dense, sparse, result):
        self.data["lookups"].append(dict(dense=self.numbers(dense), lexical=self.numbers(sparse),
                                         ranked=self.numbers(result)))

    def receipt(self, method, ids):
        """仅记录主动工具实际返回的授权轮号。与自动选史、裁剪后可见和声明分开。"""
        self.data.setdefault("receipts", []).append(dict(method=method, turns=self.numbers(ids)))

    def bind(self, history):
        self.selected = tuple(t.run_id for t in history)
        self.data["selected"] = self.numbers(self.selected)
        life = self.owner.lifecycle
        if life:
            self.extra = {t.run_id for t in life.origins if
                          t is not life.state_origin or "上次任务" in life.context}
            self.extra.update(t.run_id for t in life.active.values()
                              if t.memory.number in life.context.get("有效非驻留约定",{}))

    def qu(self, history):
        ids = {t.run_id for t in history} | self.extra
        self.seen.update(ids)
        self.data["qu"].append(sorted(self.numbers(ids)))

    def agent(self, messages, indices):
        ids = {self.selected[i] for i in indices} | self.extra
        life = self.owner.lifecycle
        if getattr(self.owner, "inputs", None):
            ids.update(self.owner.inputs.bound)
        elif life and life.scoped and (life.delta.use_state is False or life.restored):
            ids = {self.selected[i] for i in indices}
            ids.update(t.run_id for n, t in life.active.items() if n in life.context.get("有效非驻留约定",{}))
            if life.restored:
                ids.update(rid for key, rid in life.state.sources.items() if key in life.context["上次任务"])
        for m in messages:
            if not isinstance(m, ToolMessage) or m.name not in (
                    "read_conversation_turn", "search_conversation_history", "restore_task"):
                continue
            try:
                body = json.loads(m.content)
                if m.name == "restore_task" and life:
                    ids.update(t.run_id for t in life.origins if t.memory.number in body["sources"])
                turns = {x["turn"] for x in (body if isinstance(body,list) else [body])}
                ids.update(r for r in self.owner.used if self.owner.order[r] in turns)
            except (KeyError, ValueError, TypeError):
                # An unparseable tool receipt is not an attestation of any specific source.
                continue
        self.seen.update(ids)
        self.data["agent"].append(sorted(self.numbers(ids)))

    def close(self, result, delivery, inherited):
        submitted = []
        for call,_ in result.tool_exchanges():
            if call["name"] == "submit_answer":
                submitted = call["args"].get("history_turns", [])
        numbers = {n for n in submitted if type(n) is int} if isinstance(submitted, list) else set()
        declared = {r for r in self.seen if self.owner.order[r] in numbers}
        self.data.update(declared=sorted(self.numbers(declared)),
                         exposed=sorted(self.numbers(self.seen)),
                         inherited=sorted(self.numbers({t.run_id for t in inherited})),
                         cited=[c.chunk_id for c in getattr(delivery,"citations",())])
        return tuple(sorted(self.seen)), tuple(sorted(declared))
