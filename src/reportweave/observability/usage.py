"""只统计实际 DeepSeek 请求，价格单位为 USD / 百万 Token。"""
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal

from openinference.semconv.trace import SpanAttributes as A
from . import tracing as obs

# https://api-docs.deepseek.com/quick_start/pricing/  依次为命中、未命中、输出的高峰价格。
VERSION = "deepseek-usd-2026-12-21"
FLASH = ("0.006", "0.30", "1.20")
PRICES = {"deepseek-flash": FLASH, "deepseek-v4-flash": FLASH,
          "deepseek-v4-pro": ("0.044", "1.32", "3.96")}


def estimate(model, hit, miss, output, at):
    """高峰工作日可能遇法定节假日，给出费用区间而非虚构精确账单。"""
    if model not in PRICES:
        return None
    utc = at.astimezone(UTC)
    peak = utc.weekday() < 5 and (1 <= utc.hour < 4 or 6 <= utc.hour < 10)
    full = sum(Decimal(price) * n for price, n in zip(PRICES[model], (hit, miss, output))) / 1_000_000
    return float(full / 2), float(full if peak else full / 2)


def record_usage(node, model, usage, at):
    """缺失和畸形统计不能影响模型结果。未报告缓存拆分时只累加已知 Token。"""
    state = obs.current.get()
    totals = state.totals if state else {}
    values = [usage.get(k) for k in ("prompt_tokens", "completion_tokens",
              "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")] if isinstance(usage, dict) else [None] * 4
    valid = [type(n) is int and 0 <= n < 2**48 for n in values]
    prompt, output, hit, miss = values
    if not all(valid[:2]):
        return
    node.set_attributes({A.LLM_TOKEN_COUNT_PROMPT: prompt, A.LLM_TOKEN_COUNT_COMPLETION: output,
                         A.LLM_TOKEN_COUNT_TOTAL: prompt + output, "rw.usage_known": True})
    for key, n in (("input_tokens", prompt), ("output_tokens", output), ("measured_calls", 1)):
        totals[key] = totals.get(key, 0) + n
    if not all(valid) or hit + miss != prompt:
        return
    node.set_attributes({A.LLM_TOKEN_COUNT_PROMPT_DETAILS_CACHE_READ: hit, "rw.cache_miss_tokens": miss})
    for key, n in (("cache_hit_tokens", hit), ("cache_miss_tokens", miss)):
        totals[key] = totals.get(key, 0) + n
    prices = estimate(model, hit, miss, output, at)
    if prices is None:
        return
    low, high = prices
    node.set_attributes({"rw.price_version": VERSION, "rw.currency": "USD", "rw.cost_low": low, "rw.cost_high": high})
    if low == high:
        node.set_attribute(A.LLM_COST_TOTAL, low)
    for key, n in (("priced_calls", 1), ("cost_low_usd", low), ("cost_high_usd", high)):
        totals[key] = totals.get(key, 0) + n


@contextmanager
def model_call(model, stage):
    """一次物理请求对应唯一 LLM Span，异常或缺失用量时记录覆盖率。"""
    label = stage if stage in {"agent", "judge", "extract", "compose", "reflect"} else "other"
    with obs.span("deepseek." + label, "LLM") as node:
        node.set_attributes({A.LLM_MODEL_NAME: model, A.LLM_PROVIDER: "deepseek", "rw.usage_known": False})
        if state := obs.current.get():
            state.totals["calls"] = state.totals.get("calls", 0) + 1
        try:
            yield node, datetime.now(UTC)
        except Exception as exc:
            from reportweave.agent.runtime.guards import current_control
            if (control := current_control.get()) and control.token.cancelled():
                obs.failure("cancelled")
                raise
            reason = obs.classify(exc)
            node.set_attribute("rw.cause", reason)
            if state:
                state.root.set_attribute("rw.last_provider_error", reason)
            obs.failure("model_error")
            raise
