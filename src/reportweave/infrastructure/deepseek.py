"""DeepSeek 官方 HTTPS 接口。实验实例跨三个阶段计数，无隐式重试。"""

import json
import os
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from time import monotonic

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from reportweave.agent.context.metering import wire_messages
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field, SecretStr

from reportweave.agent.runtime.guards import current_control


class DeepSeekError(RuntimeError):
    """配置、连接或响应异常。错误信息不回显请求头和响应正文。"""


class DeepSeekChat(BaseChatModel):
    """把 DeepSeek 的 HTTP 接口适配为 Loop 使用的 LangChain 聊天模型。"""

    # 排除模型序列化与对象展示中的密钥字段。
    api_key: SecretStr = Field(exclude=True, repr=False)
    model: str = "deepseek-v4-flash"
    max_tokens: int = Field(default=2048, gt=0)
    timeout: float = Field(default=45, gt=0)
    # 同一实验实例的提取、Agent 和评审请求共用上限。
    max_calls: int = Field(default=12, gt=0)
    calls: list[dict] = Field(default_factory=list, exclude=True, repr=False)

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
        """发送一次同步请求，校验响应并记录该阶段的用量和耗时。"""
        control = current_control.get()
        if control and (control.token.cancelled() or control.remaining() <= 0):
            raise TimeoutError
        if len(self.calls) >= self.max_calls:
            raise DeepSeekError("本次实验的 API 请求上限已耗尽")
        # 有运行时控制时，网络超时不能超过本次调用剩余时间。
        timeout = min(self.timeout, control.remaining()) if control else self.timeout
        from reportweave.observability.usage import model_call
        with model_call(self.model, stage) as (node, at):
            from reportweave.agent.runtime.spend import current
            if meter := current.get():
                meter.preflight(self.model, stage, messages, kwargs, self.max_tokens, at)
            return self._send(messages, stage, timeout, node, at, **kwargs)

    def _send(self, messages, stage, timeout, node, at, **kwargs):
        """从供应商响应采集实际用量，截断或解析失败也可能已经计费。"""
        from reportweave.observability.usage import record_usage
        stats = {"stage": stage}
        self.calls.append(stats)  # 发出请求前计数，失败尝试也占用额度。
        start = monotonic()
        conn = HTTPSConnection("api.deepseek.com", timeout=timeout)
        try:
            payload = dict(model=self.model, messages=messages, max_tokens=self.max_tokens,
                           thinking={"type": "disabled"}, stream=False, **kwargs)
            conn.request("POST", "/chat/completions", json.dumps(payload).encode(),
                         {"Authorization": "Bearer " + self.api_key.get_secret_value(),
                          "Content-Type": "application/json"})
            response = conn.getresponse()
            stats["status"] = response.status
            if response.status != 200:
                raise DeepSeekError(f"DeepSeek {stage} 请求失败，HTTP {response.status}")
            data = json.loads(response.read())
            usage = data.get("usage") or {}
            record_usage(node, self.model, usage, at)
            if not isinstance(usage, dict):
                usage = {}
            from reportweave.agent.runtime.spend import current
            if meter := current.get():
                meter.charge(self.model, usage, at)
            stats.update(model=data.get("model"), input_tokens=usage.get("prompt_tokens"),
                         output_tokens=usage.get("completion_tokens"))
            choice = data["choices"][0]
            stats.update(finish_reason=choice.get("finish_reason"), output_limit=payload["max_tokens"])
            # HTTP 成功仍可能发生输出截断，不能直接把残缺内容交给 Loop。
            if choice["finish_reason"] not in ("stop", "tool_calls"):
                raise DeepSeekError("模型输出截断或未完成")
            return choice["message"]
        except TimeoutError:
            raise
        except (HTTPException, OSError) as exc:
            raise DeepSeekError(f"DeepSeek 连接失败 {type(exc).__name__} {getattr(exc, 'errno', '')}") from None
        except (ValueError, KeyError, IndexError, TypeError):
            raise DeepSeekError("DeepSeek 响应格式异常") from None
        finally:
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
