"""按授权范围估计工具需求。控制资源，不决定搜索词、检索路径或是否提交。"""
from dataclasses import dataclass

from langchain_core.messages import ToolMessage

from reportweave.agent.tools.contracts import ToolError


@dataclass(frozen=True)
class TaskSize:
    required: int
    expected: int
    targets: int
    prose: bool

    @classmethod
    def measure(cls, task, scope):
        allowed = {(r.stock_code, r.report_year) for r in scope.reports}
        # 无原报约束的财年可能共用比较列，不能算作必查的独立来源。
        required = {(r.stock_code, r.report_year) for r in task.facts if r.report_year}
        likely = {(r.stock_code, r.report_year or r.year) for r in task.facts}
        prose = task.answer_mode == "open" or bool(task.semantic_requirements)
        return cls(len(required & allowed), len(likely & allowed), len(task.facts), prose)

    def initial(self):
        base = 8 if self.prose else 5 if self.targets > 1 else 3
        return max(base, self.required + 2, self.expected + 2)


class ExecutionBudget:
    """每个用户轮次独立。进展只影响软额度，执行前仍要通过原有守卫。"""

    def __init__(self, review, scope, guards, meter):
        self.size = TaskSize.measure(review.task, scope)
        self.hard = guards.context.max_tool_calls
        self.initial = self.limit = min(self.hard, self.size.initial())
        self.elastic = guards.policy.execution == "elastic"
        self.meter = meter
        self.events = meter.execution if meter else []
        self.covered, self.bound, self.seen = set(), set(), set()
        self.stalls = self.previous = 0
        self.probe = self.replanned = False

    def update(self, review, choices, guards, forecast=0):
        used = guards.tool_calls
        remaining = self.limit - used
        session = review.session
        # 仅采用受信候选、已核验事实和可引用块。换词和目标自报本身不产生进展。
        keys = {f.id: (f.stock_code, f.report_year, f.year, f.metric, f.basis, f.kind)
                for f in review.task.facts}
        matches = {keys[k] for k in choices if k in keys}
        bound = {keys[k] for k in session.saved if k in keys}
        gained = (matches | bound) - self.covered
        confirmed = bound - self.bound
        novel = set(session.hits) - self.seen
        pending = len(set(keys.values()) - (matches | bound))
        self.covered.update(matches | bound)
        self.bound.update(bound)
        self.seen.update(novel)
        batch = used > self.previous
        self.previous = used
        if gained or confirmed or (novel and self.size.prose):
            self.stalls = 0
        elif batch:
            self.stalls += 1
        # 预算预检保留一次读取结果和交付的空间。真实用量仍由 Spend 逐次核对。
        reserve = False
        if self.meter and self.meter.plans:
            last = self.meter.plans[-1]
            reserve = self.meter.tokens + 2 * (last["input"] + last["output"] + forecast) > guards.policy.max_total_tokens
        reason = "hold"
        hint = ""
        if self.elastic and used:
            if reserve or self.stalls >= 2:
                reason = "reserve" if reserve else "stalled"
                self.limit = used
                hint = "保留交付预算，请根据已有证据提交并说明缺口。"
            elif remaining <= 2 and self.limit < self.hard and guards.model_calls + 1 < guards.context.max_model_calls:
                if (pending or self.size.prose) and (gained or confirmed):
                    reason = "coverage"
                    self.limit = min(self.hard, self.limit + min(4, max(2, pending - remaining)))
                elif not self.probe and batch and (pending or (self.size.prose and novel)):
                    # 开放问答没有可靠的逐块语义评分。只给一次有限试探机会。
                    self.probe = True
                    reason = "probe"
                    self.limit = min(self.hard, self.limit + 2)
            if self.stalls == 1 and self.limit > used:
                hint = "尚无新增结构化覆盖。可改变取证方向或直接交付。"
        self.events.append(dict(initial=self.initial, required=self.size.required,
                                expected=self.size.expected, hard=self.hard, used=used, limit=self.limit,
                                gained=len(gained), confirmed=len(confirmed), novel=len(novel),
                                pending=pending, reason=reason, stalls=self.stalls))
        guards.tool_limit = self.limit
        return hint

    def reject_batch(self, response, messages, guards):
        left = self.limit - guards.tool_calls
        if len(response.tool_calls) <= left:
            return False
        if self.replanned or guards.model_calls + 1 >= guards.context.max_model_calls or left <= 0:
            guards.check_batch(len(response.tool_calls))
        self.replanned = True
        self.events[-1]["rejected_batch"] = len(response.tool_calls)
        error = ToolError(code="invalid_input", message=f"整批未执行。剩余{left}次工具额度，请缩小批次或提交。")
        for call in response.tool_calls:
            messages.append(ToolMessage(content=error.model_dump_json(), status="error", tool_call_id=call["id"]))
        return True
