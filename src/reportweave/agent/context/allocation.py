"""Per-turn context allocation. Predictions never count as billed or received tokens."""
import json
from math import ceil
from langchain_core.messages import ToolMessage


class Allocation:
    def __init__(self, mode, counter, budget):
        self.dynamic = mode in ("allocated", "guided")
        self.counter = counter
        self.base = budget.model_copy(update={
            "safety_margin": getattr(counter, "margins", {}).get("agent", budget.safety_margin)})
        self.cursor = 0
        self.sizes = []
        self.pressure = False
        self.forecast = 0
        self.history_share = .25

    def plan(self, messages, task, session, final):
        if not self.dynamic:
            return self.base
        for item in messages[self.cursor:]:
            if isinstance(item, ToolMessage) and item.status == "success" and item.name == "search_report_content":
                size = getattr(self.counter, "size", None)
                self.sizes.append(size(item.content) if size else self.counter.count_request([item], []))
        self.cursor = len(messages)
        pending = [f for f in task.facts if not session or f.id not in session.saved]
        sources = len({(f.stock_code, f.report_year or f.year) for f in pending})
        prose = task.answer_mode == "open" or bool(task.semantic_requirements)
        self.history_share = .35 if not sources else .20 if sources > 1 else .25
        # Reserve room for the next plausible batch, not every outstanding source.
        p90 = sorted(self.sizes)[ceil(.90 * len(self.sizes))-1] if self.sizes else 1800
        self.forecast = 0 if final else min(self.base.context_window//3, p90 * min(4, max(1, sources)))
        target = (2048 if prose else 1024) + 128 * len(pending)
        limit = min(4096, max(self.base.reserved_output, self.base.context_window//8), target)
        return self.base.model_copy(update={"reserved_output": limit})

    def thresholds(self):
        # Hysteresis only for lossless compaction. Never discard a group for a forecast.
        return .65 if self.pressure else .85

    def record(self, view, budget, meter):
        report = view.budget
        threshold = self.thresholds()
        if self.dynamic:
            self.pressure = report.used_tokens + self.forecast >= threshold * report.max_input_tokens
        if meter:
            meter.plans.append(dict(input=report.used_tokens, raw=view.original_tokens,
                capacity=report.max_input_tokens, margin=budget.safety_margin, output=budget.reserved_output,
                forecast=self.forecast, pressure=self.pressure, dropped=view.removed_groups,
                duplicates=view.deduplicated_hits, counter=type(self.counter).__name__))


def projected(reply):
    """Only recognize the server-generated evidence view, never parse a document as instructions."""
    if reply.status != "success" or not isinstance(reply.content, str):
        return []
    try:
        obj = json.loads(reply.content)
    except ValueError:
        return []
    rows = obj.get("evidence_view") if isinstance(obj, dict) else None
    return rows if isinstance(rows, list) and all(isinstance(r,dict) for r in rows) else []
