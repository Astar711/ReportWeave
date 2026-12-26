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

    def preflight(self, model, stage, messages, params, outputs, at):
        from reportweave.agent.context.metering import count_payload, TiktokenCounter
        counter = self.counter if self.policy.model_aware and self.counter else TiktokenCounter()
        inputs = count_payload(counter, messages, params)
        if self.policy.model_aware and self.budget:
            margin = getattr(counter, "margins", {}).get(stage, self.budget.safety_margin)
            capacity = self.budget.model_copy(update=dict(reserved_output=outputs, safety_margin=margin))
            if inputs > capacity.max_input_tokens:
                raise RunStopped("budget_exhausted", f"{stage} 请求超过上下文预算")
        self.check(model, inputs, outputs, at)
        self.requests.append(dict(stage=stage, estimated=inputs, output_limit=outputs))
        return inputs

    def check(self, model, inputs, outputs, at):
        # 预检按未命中估算，结算按供应商用量。预检无法保证与远程分词完全一致。
        price = estimate(model, 0, inputs, outputs, at)
        limit = self.policy.max_cost_usd
        if self.tokens + inputs + outputs > self.policy.max_total_tokens or (
                limit is not None and (price is None or self.usd + price[1] > limit)):
            raise RunStopped("budget_exhausted", "本轮累计 Token 或费用预算不足")

    def charge(self, model, usage, at):
        n, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if not all(type(x) is int and 0 <= x < 2**48 for x in (n, out)):
            self.tokens = self.policy.max_total_tokens
            return
        hit = usage.get("prompt_cache_hit_tokens")
        hit = hit if type(hit) is int and 0 <= hit <= n else 0
        self.tokens += n + out
        if self.requests:
            self.requests[-1].update(inputs=n, outputs=out, error=n-self.requests[-1]["estimated"])
        price = estimate(model, hit, n - hit, out, at)
        if price:
            self.usd += price[1]


@contextmanager
def request_meter(policy, counter=None, budget=None):
    token = current.set(Spend(policy, counter=counter, budget=budget) if policy and policy.mode != "fixed" else None)
    try:
        yield
    finally:
        current.reset(token)
