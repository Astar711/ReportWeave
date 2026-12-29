"""按用户轮次隔离供应商用量，包括理解、执行与核验。"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from reportweave.observability.usage import estimate
from .guards import GuardPolicy, RunStopped

current = ContextVar("turn_spend", default=None)


@dataclass
class Spend:
    policy: GuardPolicy
    tokens: int = 0
    usd: float = 0
    counter: object = None
    budget: object = None
    plans: list = field(default_factory=list)
    requests: list = field(default_factory=list)
    execution: list = field(default_factory=list)
    reserve_judge: bool = False
    review_output: int = 2048
    unknown_tokens: int = 0
    unknown_usd: float = 0.0

    def reserved_calls(self, stage):
        return int(self.reserve_judge and stage in {"agent", "compose", "reflect"})

    def preflight(self, model, stage, messages, params, outputs, at):
        from reportweave.agent.context.metering import count_payload, TiktokenCounter
        counter = self.counter if self.policy.model_aware and self.counter else TiktokenCounter()
        inputs = count_payload(counter, messages, params)
        if self.policy.model_aware and self.budget:
            margin = getattr(counter, "margins", {}).get(stage, self.budget.safety_margin)
            capacity = self.budget.model_copy(update=dict(reserved_output=outputs, safety_margin=margin))
            if inputs > capacity.max_input_tokens:
                raise RunStopped("budget_exhausted", f"{stage} 请求超过上下文预算")
        # 给必要的开放评审留一次调用及输入空间。真正评审前仍按完整请求检查。
        hold = self.reserved_calls(stage)
        self.check(model, inputs + hold * 2048, outputs + hold * self.review_output, at)
        price = estimate(model, 0, inputs, outputs, at)
        upper = price[1] if price else 0.0
        self.requests.append(dict(stage=stage, estimated=inputs, output_limit=outputs,
                                  reserved_usd=upper, settlement="reserved"))
        self.tokens += inputs + outputs
        self.usd += upper
        return inputs

    def check(self, model, inputs, outputs, at):
        # 预检按未命中估算，结算按供应商用量。预检无法保证与远程分词完全一致。
        price = estimate(model, 0, inputs, outputs, at)
        limit = self.policy.max_cost_usd
        if self.tokens + inputs + outputs > self.policy.max_total_tokens or (
                limit is not None and (price is None or self.usd + price[1] > limit)):
            raise RunStopped("budget_exhausted", "本轮累计 Token 或费用预算不足")

    def settle(self, status):
        """只有明确未受理或已取得真实用量才释放预占。重复收尾无副作用。"""
        if not self.requests or self.requests[-1]["settlement"] != "reserved":
            return
        row = self.requests[-1]
        row["settlement"] = status
        reserved = row["estimated"] + row["output_limit"]
        if status == "unknown":
            self.unknown_tokens += reserved
            self.unknown_usd += row["reserved_usd"]
            return
        self.tokens -= reserved
        self.usd -= row["reserved_usd"]

    def charge(self, model, usage, at):
        if self.requests and self.requests[-1]["settlement"] != "reserved":
            return
        n, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if not all(type(x) is int and 0 <= x < 2**48 for x in (n, out)):
            self.settle("unknown")
            return
        self.settle("measured")
        hit = usage.get("prompt_cache_hit_tokens")
        miss = usage.get("prompt_cache_miss_tokens")
        if not (type(hit) is int and type(miss) is int and 0 <= hit <= n and hit+miss == n):
            hit = 0
        self.tokens += n + out
        if self.requests:
            self.requests[-1].update(inputs=n, outputs=out, error=n-self.requests[-1]["estimated"])
        price = estimate(model, hit, n - hit, out, at)
        if price:
            self.usd += price[1]


@contextmanager
def request_meter(policy, counter=None, budget=None):
    enabled = policy and (policy.mode != "fixed" or budget is not None)
    token = current.set(Spend(policy, counter=counter, budget=budget) if enabled else None)
    try:
        yield
    finally:
        meter = current.get()
        current.reset(token)
        if meter and meter.requests:
            from reportweave.observability import tracing as obs
            if state := obs.current.get():
                state.totals.update(unknown_calls=sum(r["settlement"] == "unknown" for r in meter.requests),
                                    unknown_reserved_tokens=meter.unknown_tokens,
                                    unknown_reserved_usd=meter.unknown_usd,
                                    budget_tokens=meter.tokens, budget_usd=meter.usd)
