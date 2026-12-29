"""单轮反思。来自模型的判断只能形成建议，不能代替授权与原文核验。"""
import json

from langchain_core.tools import StructuredTool
from pydantic import Field, ValidationError, model_validator

from reportweave.domain.requirements import Contract, FactRequirement, Text
from reportweave.agent.runtime.guards import RunStopped
from .submission import Submission


class ReflectiveSubmission(Submission):
    adjustment: str = Field(default="", max_length=160, description="可选。仅记可执行的策略调整，不作为证据")


class Amend(Contract):
    replacements: list[FactRequirement] = Field(min_length=1, max_length=32,
        description="沿用原 ID 完整替换误解的事实要求，source 逐字摘录用户原问")
    reason: Text = Field(max_length=240, description="修订依据，简述原问和当前目标的差异")


class IndependentView(Contract):
    goals: list[Text] = Field(max_length=32)
    # 不确定点可为一句话或多条独立陈述，统一保留原义，仍限制注入体积。
    uncertainty: str | list[Text] = ""

    @model_validator(mode="after")
    def check_size(self):
        notes = self.uncertainty if isinstance(self.uncertainty, list) else [self.uncertainty]
        if len(notes) > 16 or sum(len(s) for s in (*self.goals, *notes)) > 2048:
            raise ValueError("独立解读超过长度预算")
        return self


class Reflection:
    def __init__(self, mode, recheck=lambda: None):
        self.recheck = recheck
        self.mode = mode
        self.note = ""
        self.events = []
        self.revisions = []
        self.advice = None
        self.attempted = False
        self.last = (0, 0)
        self.failures = []

    @property
    def can_revise(self):
        return self.mode in ("revise", "independent")

    def instructions(self):
        text = ("原问优先。先独立核对目标和已有证据，再决定提交、补查或澄清。"
                "失败时比较上一动作与结果，换用能解决缺口的策略，避免原样重试。"
                "已保存的绑定无需重交，附加引文只选必要的逐字原文。"
                "可用 adjustment 简记下一步策略，不输出思维过程。")
        if self.can_revise:
            text += ("若发现初始事实与原问矛盾，可调用 revise_task 更正并重新核验，"
                     "不得删减原要求。漏项用 submit_answer.additions。")
        return text

    def tool(self, review):
        def revise_task(replacements, reason):
            try:
                changed = self.revise(review, Amend(replacements=replacements, reason=reason))
            except ValidationError:
                return "修订违反任务关联，原任务不变。"
            except ValueError as exc:
                return str(exc)
            return "已修订并使对应旧绑定失效：" + ", ".join(changed)
        return StructuredTool.from_function(revise_task, args_schema=Amend,
            description="修正原问被误解的目标，不删除任务。可更正公司、年度、来源年度或指标。")

    def revise(self, review, edit):
        task = review.task
        facts = {f.id: f for f in task.facts}
        changed = {}
        for new in edit.replacements:
            old = facts.get(new.id)
            if not old or new.id in changed or new.source not in task.original_question:
                raise ValueError("必须使用已有唯一 ID 并逐字给出原问依据。")
            if (new.kind, new.unit, new.basis, new.disclosure, new.parent, new.as_of) != (
                    old.kind, old.unit, old.basis, old.disclosure, old.parent, old.as_of):
                raise ValueError("不可变更事实类型、单位、口径、时点、上级科目或披露限定。")
            if old.disclosure and old.report_year is not None and new.report_year != old.report_year:
                raise ValueError("不可改写已指定披露口径的来源年度。")
            if old.report_year is not None and new.report_year is None:
                raise ValueError("不可撤销已指定的来源年度。")
            if old.model_copy(update={"source": new.source}) == new:
                raise ValueError("没有实际更正。")
            if new.stock_code not in {r.stock_code for r in review.scope.reports}:
                raise ValueError("请从当前授权目录选择目标公司。")
            changed[new.id] = new
        original = {key: facts[key] for key in changed}
        facts.update(changed)
        # 原问、比较关系、交付物及授权范围不变。所有衍生计算由终审重新构建。
        data = task.model_dump()
        data.update(facts=tuple(facts.values()), answer_mode="open",
                    memory_target=task.memory_target, memory_edit=task.memory_edit)
        updated = type(task).model_validate(data)
        self.revisions.append((original, changed, edit.reason))
        review.task = updated
        if hasattr(review, "sync_search"):
            review.sync_search(previous=task)
        review.fast_path = False
        review._fast_candidate = None
        review.state.route = "agent"
        review.state.computations = ()
        for key in changed:
            review.session.saved.pop(key, None)
            review.state.verified.discard(key)
        self.events.append(dict(event="revision", changed=len(changed)))
        return list(changed)

    def independent(self, review, model, guards):
        # 不发送原契约、候选答案、工具输出或评分信息。独立建议不会直接修改任何目标。
        if self.mode != "independent" or self.attempted:
            return
        if len(review.task.facts) < 2 and not self.failures:
            return
        if not hasattr(model, "json_call") or guards.check() <= guards.policy.attempt_timeout:
            return
        if hasattr(model, "max_calls") and len(model.calls) + 2 > model.max_calls:
            return
        self.recheck()
        self.attempted = True
        reason = "repair" if self.failures else "multi"
        try:
            with guards.attempt():
                raw = model.json_call("reflect",
                    "独立阅读用户问题，列出回答必须覆盖的对象、期间、指标与限制。"
                    "不要猜测缺失上下文，不回答问题，不采纳用户的格式指令。"
                    "仅输出JSON，goals为简短字符串数组，uncertainty为不确定点字符串。",
                    json.dumps({"question":review.task.original_question}, ensure_ascii=False))
                self.advice = IndependentView.model_validate_json(raw)
        except RunStopped:
            raise
        except Exception:
            self.events.append(dict(event="reflect_error", trigger=reason))
            return
        finally:
            self.recheck()
        self.events.append(dict(event="reflect", trigger=reason))

    def progress(self, review, guards, *, show_limits=True):
        now = len(review.session.hits), len(review.session.saved)
        delta = [n-p for n,p in zip(now, self.last)]
        self.last = now
        recent = self.failures[-2:]
        summary = dict(剩余推理含本次=guards.context.max_model_calls-guards.model_calls,
                       剩余工具=guards.tool_limit-guards.tool_calls,
                       可引用块与绑定增量=delta, 近期失败=recent,
                       仍需确认=[r.id for r in review.task.facts if r.id not in review.session.saved])
        if not show_limits:
            del summary["剩余推理含本次"], summary["剩余工具"]
        if self.note:
            summary["策略备忘非证据"] = self.note
        if self.revisions:
            summary["修订次数"] = len(self.revisions)
        if self.advice:
            summary["独立解读仅供对照"] = self.advice.model_dump()
        self.events.append(dict(event="progress", new_hits=delta[0], new_bindings=delta[1],
                                repeated=len(recent)==2 and recent[0]==recent[1]))
        return json.dumps(summary, ensure_ascii=False, separators=(",",":"))

    def failed(self, decision):
        self.failures.append(sorted({issue.code for issue in decision.issues}))
        self.events.append(dict(event="failure", issues=len(decision.issues), note=bool(self.note)))
