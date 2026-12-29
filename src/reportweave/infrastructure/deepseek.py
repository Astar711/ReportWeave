"""DeepSeek HTTPS 适配器。只有明确未送达或被限流的请求可有界重发。"""

import json
import os
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from random import uniform
from ssl import SSLCertVerificationError
from time import sleep
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from time import monotonic
from typing import ClassVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from reportweave.agent.context.metering import wire_messages
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field, PrivateAttr, SecretStr

from reportweave.agent.runtime.guards import RunStopped, current_control
from reportweave.agent.runtime.spend import current
from reportweave.observability import tracing as obs
from reportweave.reliability import Circuit, CircuitOpen, DependencyError, Fault


class DeepSeekError(DependencyError):
    """配置、连接或响应异常。错误信息不回显请求头和响应正文。"""


class NotAccepted(DeepSeekError):
    def __init__(self, message, fault, wait=0.0):
        super().__init__(message, fault)
        self.wait = wait


def retry_after(value, at):
    if not isinstance(value, str):
        return 0.0
    try:
        if value.isdecimal():
            return float(value)
        return max(0.0, (parsedate_to_datetime(value) - at).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return float("inf")  # 非法提示不猜测重试窗口。


class DeepSeekChat(BaseChatModel):
    """把 DeepSeek 的 HTTP 接口适配为 Loop 使用的 LangChain 聊天模型。"""

    # 排除模型序列化与对象展示中的密钥字段。
    api_key: SecretStr = Field(exclude=True, repr=False)
    supports_checkpoints: ClassVar[bool] = True
    model: str = "deepseek-v4-flash"
    max_tokens: int = Field(default=2048, gt=0)
    timeout: float = Field(default=45, gt=0)
    # 同一实验实例的提取、Agent 和评审请求共用上限。
    max_calls: int = Field(default=12, gt=0)
    calls: list[dict] = Field(default_factory=list, exclude=True, repr=False)
    # 聊天工厂浅拷贝每轮 calls，保留同一服务实例的健康状态。
    _circuit: Circuit = PrivateAttr(default_factory=Circuit)

    @classmethod
    def from_env(cls, path: Path = Path(".env"), **kwargs):
        """读取本地配置并创建实例，优先使用非空系统环境变量。"""
        values = {}
        if path.is_file():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                name, _, value = line.partition("=")
                values[name.strip()] = value.strip().strip("'\"")
        key = os.environ.get("DEEPSEEK_API_KEY") or values.get("DEEPSEEK_API_KEY")
        if not key or not key.isascii() or not key.isprintable():
            raise DeepSeekError("请在环境变量或项目 .env 中配置有效 DEEPSEEK_API_KEY")
        model = os.environ.get("DEEPSEEK_MODEL") or values.get("DEEPSEEK_MODEL", "deepseek-v4-flash")
        return cls(api_key=SecretStr(key), model=model, **kwargs)

    @property
    def _llm_type(self):
        """标识适配器类型，实际请求的模型名由 model 字段决定。"""
        return "reportweave-deepseek"

    def bind_tools(self, tools, **kwargs):
        """把工具转换为接口支持的描述，绑定到后续请求，此处不执行工具。"""
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def _request(self, messages, stage, **kwargs):
        from reportweave.agent.runtime.checkpoint import active
        if journal := active.get():
            meter = current.get()
            if meter is None:
                journal.stop()
            return journal.model(self, stage, messages, kwargs, meter,
                                 lambda: self._perform(messages, stage, **kwargs))
        return self._perform(messages, stage, **kwargs)

    def _perform(self, messages, stage, **kwargs):
        """物理尝试逐次预检。连接、退避和读取共同消耗本次调用窗口。"""
        from reportweave.agent.runtime.checkpoint import active
        control = current_control.get()
        meter = current.get()
        attempts = meter.policy.max_provider_attempts if meter else 1
        deadline = monotonic() + self.timeout
        if control:
            deadline = min(control.deadline, deadline)
        if meter:
            deadline = min(deadline, monotonic() + meter.policy.attempt_timeout)

        def cancelled():
            return control is not None and control.token.cancelled()

        def remaining():
            left = deadline - monotonic()
            if cancelled() or left <= 0:
                raise TimeoutError
            return left

        from reportweave.observability.usage import model_call
        for index in range(attempts):
            remaining()
            if len(self.calls) + (meter.reserved_calls(stage) if meter else 0) >= self.max_calls:
                if meter:
                    raise RunStopped("budget_exhausted", "模型物理调用上限已耗尽")
                raise DeepSeekError("本次实验的 API 请求上限已耗尽")
            try:
                with self._circuit.permit(cancelled=cancelled):
                    if meter:
                        meter.preflight(self.model, stage, messages, kwargs, self.max_tokens, datetime.now(UTC))
                    try:
                        remaining()
                        if meter and (journal := active.get()):
                            journal.reserve(meter)
                        timeout = remaining()
                    except TimeoutError:
                        if meter:
                            meter.settle("not_sent")
                        raise
                    try:
                        with model_call(self.model, stage) as (node, at):
                            node.set_attribute("rw.attempt", index + 1)
                            if index and (state := obs.current.get()):
                                state.totals["provider_retries"] = state.totals.get("provider_retries", 0) + 1
                            answer = self._send(messages, stage, timeout, node, at, **kwargs)
                            remaining()
                            return answer
                    finally:
                        if meter:
                            meter.settle("unknown")
            except CircuitOpen:
                obs.failure(Fault.OPEN.value)
                raise DeepSeekError("模型暂不可用", Fault.OPEN) from None
            except NotAccepted as exc:
                if index + 1 >= attempts:
                    raise
                wait = max(exc.wait, uniform(0, min(5.0, meter.policy.backoff_seconds * 2**index)))
                if wait >= remaining():
                    raise
                if control:
                    control.token.wait(wait)
                else:
                    sleep(wait)

    def _send(self, messages, stage, timeout, node, at, **kwargs):
        """从供应商响应采集实际用量，截断或解析失败也可能已经计费。"""
        from reportweave.observability.usage import record_usage
        stats = {"stage": stage}
        self.calls.append(stats)  # 发出请求前计数，失败尝试也占用额度。
        start = monotonic()
        meter = current.get()
        conn = HTTPSConnection("api.deepseek.com", timeout=timeout)
        sent = False

        def refresh():
            left = timeout - (monotonic() - start)
            control = current_control.get()
            if left <= 0 or (control and control.token.cancelled()):
                raise TimeoutError
            if conn.sock:
                conn.sock.settimeout(left)

        try:
            payload = dict(model=self.model, messages=messages, max_tokens=self.max_tokens,
                           thinking={"type": "disabled"}, stream=False, **kwargs)
            body = json.dumps(payload).encode()
            conn.connect()
            refresh()
            sent = True  # request 中断也可能已有部分数据送达。
            conn.request("POST", "/chat/completions", body,
                         {"Authorization": "Bearer " + self.api_key.get_secret_value(),
                          "Content-Type": "application/json"})
            refresh()
            response = conn.getresponse()
            stats["status"] = response.status
            if response.status != 200:
                message = f"DeepSeek {stage} 请求失败，HTTP {response.status}"
                if response.status == 429:
                    if meter:
                        meter.settle("rejected")
                    raise NotAccepted(message, Fault.BUSY, retry_after(response.getheader("Retry-After"), at))
                if response.status in {400, 401, 403, 404, 422} and meter:
                    meter.settle("rejected")
                cause = (Fault.UNAVAILABLE if response.status >= 500 else
                         Fault.CONFIG if response.status in {401, 403} else Fault.INVALID)
                raise DeepSeekError(message, cause)
            refresh()
            data = json.loads(response.read())
            usage = data.get("usage") or {}
            record_usage(node, self.model, usage, at)
            if not isinstance(usage, dict):
                usage = {}
            if meter:
                meter.charge(self.model, usage, at)
            stats.update(model=data.get("model"), input_tokens=usage.get("prompt_tokens"),
                         output_tokens=usage.get("completion_tokens"))
            choice = data["choices"][0]
            stats.update(finish_reason=choice.get("finish_reason"), output_limit=payload["max_tokens"])
            # HTTP 成功仍可能发生输出截断，不能直接把残缺内容交给 Loop。
            if choice["finish_reason"] not in ("stop", "tool_calls"):
                raise DeepSeekError("模型输出截断或未完成", Fault.INVALID)
            if not isinstance(choice["message"], dict):
                raise TypeError
            return choice["message"]
        except SSLCertVerificationError:
            raise DeepSeekError("模型服务证书异常", Fault.INVALID) from None
        except TimeoutError:
            if not sent:
                raise NotAccepted("模型连接超时", Fault.TIMEOUT) from None
            raise
        except (HTTPException, OSError):
            if not sent:
                raise NotAccepted("模型连接失败", Fault.CONNECTION) from None
            raise DeepSeekError("模型响应中断，用量未知", Fault.CONNECTION) from None
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise DeepSeekError("DeepSeek 响应格式异常", Fault.INVALID) from None
        finally:
            if meter and not sent:
                meter.settle("not_sent")
            stats["elapsed_ms"] = round((monotonic() - start) * 1000)
            conn.close()

    def json_call(self, stage, system, prompt):
        """供需求提取和独立评审请求 JSON，业务字段由调用方进一步校验。"""
        result = self._request([{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                               stage, response_format={"type": "json_object"})
        if stage == "judge":
            decision = json.loads(result["content"])
            self.calls[-1]["decision"] = decision.get("status")
            self.calls[-1]["issue_codes"] = [issue.get("code") for issue in decision.get("issues", [])]
        return result["content"]

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        """实现 BaseChatModel 的生成方法，将接口响应转回 LangChain 消息。"""
        params = {"tools": kwargs["tools"]} if kwargs.get("tools") else {}
        if stop:
            params["stop"] = stop
        # 将系统消息、用户消息和工具交互转换为接口请求格式。
        wire = wire_messages(messages)
        reply = self._request(wire, "agent", **params)
        # 接口返回的 arguments 是 JSON 字符串。解析成参数字典，并保留调用 ID 配对回执。
        calls = [dict(id=c["id"], name=c["function"]["name"], args=json.loads(c["function"]["arguments"]))
                 for c in reply.get("tool_calls") or ()]
        msg = AIMessage(content=reply.get("content") or "", tool_calls=calls)
        return ChatResult(generations=[ChatGeneration(message=msg)])
