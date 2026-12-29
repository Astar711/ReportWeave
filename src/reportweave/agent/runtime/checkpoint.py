"""后台问答的有序回执。只重放已确认的外部结果，纯计算、授权和规则核验重新执行。"""
from contextvars import ContextVar
from hashlib import sha256
import json
from uuid import uuid4

from reportweave.observability import tracing as obs
from reportweave.reliability import DependencyError, PartialSearch
from .guards import RunStopped

active = ContextVar("execution_checkpoint", default=None)
SCHEMA = 1


class CheckpointError(RuntimeError):
    """回放已偏离，不能尝试猜测下一步。"""

    def __init__(self, code="checkpoint_invalid"):
        self.code = code
        super().__init__("不能安全继续原任务")


def digest(data):
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode()).hexdigest()


def initial(index, allowed, profiles):
    return dict(schema=SCHEMA, run_id=uuid4().hex, index=index, allowed=sorted(allowed),
                profiles=profiles, steps=[])


class Journal:
    """每次执行独占一个游标。持久化回调负责检查租约和身份。"""

    def __init__(self, data, persist, load_document):
        self.data, self.persist, self.load_document = data, persist, load_document
        self.cursor = 0
        self.failure = None
        self.model_step = None
        self.financial = None
        self.spend = {}
        self.docs = {}
        self.reused = 0
        self.flush_barriers = False

    def stop(self, code="checkpoint_invalid"):
        self.failure = CheckpointError(code)
        raise self.failure

    def check(self):
        if self.failure:
            raise self.failure

    def save(self):
        self.check()
        try:
            self.persist(self.data, self.spend)
        except Exception as exc:
            # 即使工具包装层吞掉异常，此后也不能发新请求或提交。
            self.failure = exc
            raise

    def open_step(self, kind, params):
        self.check()
        steps = self.data["steps"]
        key = digest(params)
        number = self.cursor
        self.cursor += 1
        if number == len(steps):
            step = dict(kind=kind, key=key, number=number)
            steps.append(step)
            return step, False
        step = steps[number]
        if (step["number"], step["kind"], step["key"]) != (number, kind, key):
            self.stop()
        if "result" in step:
            self.reused += 1
            obs.trace.get_current_span().add_event("checkpoint.replay", {"rw.step": number, "rw.kind": kind})
            return step, True
        # 仅允许末尾的一次只读尝试，或同时预占、尚未确认的相邻两次只读尝试。
        pending_pair = (number == len(steps) - 2 and step.get("pair") and steps[-1].get("pair")
                        and steps[-1]["kind"] == "search" and "result" not in steps[-1])
        if kind != "search" or (number != len(steps) - 1 and not pending_pair):
            self.stop("uncertain_call" if kind.startswith("model.") else "checkpoint_invalid")
        return step, False

    def barrier(self, kind, value):
        step, reused = self.open_step(kind, value)
        if not reused:
            step["result"] = True
            # 确定性步骤可随下一次外部操作的发送前预占一同保存。
            # 已核验的交付仍在提交前独立落点，恢复不跨过任何未登记的外部调用。
            if kind == "verified" or self.flush_barriers:
                self.save()

    def ready(self):
        self.check()
        if self.cursor != len(self.data["steps"]) or any("result" not in s for s in self.data["steps"]):
            self.stop()

    def model(self, client, stage, messages, params, meter, invoke):
        """按逻辑调用回放输出。每次重发单独占用请求次数与费用。"""
        step, reused = self.open_step("model." + stage, [client.model, client.max_tokens, messages, params])
        if reused:
            if step.get("receipt") != digest([step["result"], step["charges"], step["balance"]]):
                self.stop()
            for item in step["charges"]:
                client.calls.append(dict(stage=stage, replay=True))
                meter.requests.append(item.copy())
            self.spend = step["balance"]
            meter.tokens, meter.usd = self.spend["tokens"], self.spend["usd"]
            meter.unknown_tokens = self.spend["unknown_tokens"]
            meter.unknown_usd = self.spend["unknown_usd"]
            if len(client.calls) != self.spend["calls"]:
                self.stop()
            return step["result"]
        self.model_step = step
        start = len(meter.requests)
        try:
            answer = invoke()
            # 只保留业务输出和原生工具动作，不存输入消息、凭证或隐藏推理字段。
            result = {"content": answer.get("content")}
            if answer.get("tool_calls"):
                result["tool_calls"] = [
                    {"id": call["id"], "function": {key: call["function"][key]
                                                    for key in ("name", "arguments")}}
                    for call in answer["tool_calls"]
                ]
            step.update(result=result, charges=meter.requests[start:])
            self.balance(meter)
            step["balance"] = self.spend
            step["receipt"] = digest([result, step["charges"], self.spend])
            self.save()
            return answer
        except Exception:
            if not self.failure and "result" not in step and len(meter.requests) > start:
                self.balance(meter)
                self.save()
            raise
        finally:
            self.model_step = None

    def balance(self, meter):
        pending = [r for r in meter.requests if r["settlement"] == "reserved"]
        self.spend = dict(tokens=meter.tokens, usd=meter.usd, calls=len(meter.requests),
                          unknown_tokens=meter.unknown_tokens + sum(r["estimated"] + r["output_limit"] for r in pending),
                          unknown_usd=meter.unknown_usd + sum(r["reserved_usd"] for r in pending))

    def reserve(self, meter):
        """发送前记录不确定性。此处之后即使进程被杀，也不能自动重复付费调用。"""
        self.balance(meter)
        self.model_step["balance"] = self.spend
        self.save()

    def reserve_pair(self, params):
        """两个首尝试在任何一个出发前同时登记。进程丢失时只剩各自的重试额度。"""
        steps = self.data["steps"]
        if self.cursor != len(steps) or len(params) != 2:
            self.stop()
        for p in params:
            if p["document_version_id"] not in self.data["allowed"]:
                self.stop()
            steps.append(dict(kind="search", key=digest(p), number=len(steps), pair=True, attempts=1))
        self.save()

    def search(self, guards, params, run, *, prepaid=False):
        step, reused = self.open_step("search", params)
        version = params["document_version_id"]
        if version not in self.data["allowed"]:
            self.stop()
        if prepaid and (reused or not step.get("pair") or step["attempts"] != 1):
            self.stop()
        used = 0 if prepaid else step.get("attempts", 0)
        guards.search_attempts += used
        if reused:
            error = step["result"].get("error")
            if error:
                guards.attempts.append("reused_error")
                raise {"timeout": TimeoutError, "dependency": DependencyError,
                       "failed": RuntimeError}[error]("检索未成功")
            try:
                saved = step["result"]
                if saved["refs"] and version not in self.docs:
                    self.docs[version] = self.load_document(version)
                chunks = tuple(self.docs[version].get(key) for key in saved["refs"])
                if any(c.document_version_id != version for c in chunks) or self._chunks(chunks) != saved["digest"]:
                    self.stop()
                if self.financial:
                    f = saved["financial"]
                    self.financial.matches = {k: tuple(v) for k, v in f["matches"].items()}
                    self.financial.returned = {tuple(v) for v in f["returned"]}
                    self.financial.conflicts = set(f["conflicts"])
                    self.financial.trace = f["trace"].copy()
                guards.attempts.append("reused")
                if saved["missing"]:
                    guards.missing_channels.update(saved["missing"])
                    return PartialSearch(chunks, tuple(saved["missing"]))
                return chunks
            except Exception:
                self.stop()
        if used >= guards.policy.max_search_attempts:
            self.stop("recovery_exhausted")

        def before(index):
            if prepaid and index == 0:
                return
            step["attempts"] = index + 1
            self.save()

        try:
            value = run(used, before)
        except RunStopped:
            raise
        except Exception as exc:
            # 已送达工具层的失败也参与后续推理，按同一类安全错误重建观察。
            error = ("timeout" if isinstance(exc, TimeoutError) else
                     "dependency" if isinstance(exc, DependencyError) else "failed")
            step["result"] = {"error": error}
            self.save()
            raise
        partial = isinstance(value, PartialSearch)
        chunks = value.chunks if partial else value
        if len(chunks) > params["limit"] or any(c.document_version_id != version for c in chunks):
            self.stop()
        saved = dict(refs=[c.chunk_id for c in chunks], digest=self._chunks(chunks),
                     missing=list(value.missing) if partial else [])
        if self.financial:
            f = self.financial
            saved["financial"] = dict(matches=f.matches.copy(), returned=sorted(f.returned),
                                      conflicts=sorted(f.conflicts), trace=f.trace.copy())
        step["result"] = saved
        self.save()
        return value

    @staticmethod
    def _chunks(chunks):
        return digest([c.model_dump(mode="json") for c in chunks])
