"""Append-only edits and a bounded projection of the current topic, stored with the turn."""
import json
from typing import Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Delta(Record):
    """QU proposes only changes. A temporary request never replaces the standing task."""
    use_state: bool | None = None
    transition: Literal["follow", "switch", "temporary"] = "follow"
    scope: Literal["session", "topic", "turn"] = "session"
    topic: str | None = Field(default=None, max_length=80)
    preference: str | None = Field(default=None, max_length=80)
    objective: str | None = Field(default=None, max_length=120)
    uses: tuple[int, ...] = Field(default=(), max_length=8)


class Change(Record):
    action: Literal["add", "update", "forget", "unpin", "merge", "none"] = "none"
    scope: Literal["session", "topic", "turn"] = "session"
    transition: Literal["follow", "switch", "temporary"] = "follow"
    expired: tuple[str, ...] = ()
    depends: tuple[str, ...] = ()
    corrected: bool = False


class SessionState(Record):
    """Each field has a source turn. Business periods live in constraints, never in event time."""
    fields: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    sources: dict[str, str] = Field(default_factory=dict)
    depends: tuple[str, ...] = ()

    def project(self, rid, delta, delivery, codes, task, dependencies):
        if delta.transition == "temporary" or delta.scope == "turn":
            return self
        reset = delta.transition == "switch"
        values = {} if reset else self.fields.copy()
        sources = {} if reset else self.sources.copy()

        def set_field(name, entries):
            unique = tuple(dict.fromkeys(str(x)[:120] for x in entries if x))
            if unique:
                values[name], sources[name] = unique[:8], rid
            else:
                values.pop(name, None)
                sources.pop(name, None)

        for key in ("topic", "objective", "preference"):
            text = getattr(delta, key)
            if text is not None:
                set_field(key, [text])
        facts = getattr(delivery, "facts", ())
        if facts and not getattr(delivery, "pending_review", ()):
            # Facts come from verified delivery, never from a free-form model patch.
            set_field("entities", [codes[f.citation.document_version_id] for f in facts])
            set_field("metrics", [f.metric for f in facts])
            set_field("constraints", [f"{f.year}年 {f.basis or ''} {f.unit}" for f in facts])
            set_field("documents", [f.citation.document_version_id for f in facts])
        if task:
            set_field("unresolved", [*task.ambiguities, *getattr(delivery, "pending_review", ())])
        carried = set(self.depends) if any(v != rid for v in sources.values()) else set()
        return SessionState(fields=values, sources=sources, depends=tuple(sorted(carried | dependencies)))


class Lifecycle:
    """One request, one pending revision. All mutations become durable in append_delivery."""
    def __init__(self, mode, snapshot, authorized, strategy="baseline"):
        self.mode = mode
        self.structured = mode in ("state", "agent")
        self.strategy = strategy if self.structured else "baseline"
        self.scoped = self.strategy in ("scoped", "recover")
        self.restored = None
        self.allowed = {t.run_id: t for t in authorized}
        self.delta = Delta()
        self.corrected = False
        self.task = None
        self.pending = None
        self.target = 0
        self.visible = set()
        self.active = {}
        self.blocked = set()
        self.state = SessionState()
        self.state_origin = None
        allowed = {t.run_id for t in authorized}
        for turn in snapshot:
            m = turn.memory
            if not m:
                continue
            if m.retire and m.removed:
                self.blocked.add(m.removed)
            if m.event:
                self.blocked.update(m.event.expired)
            if turn.run_id in allowed and m.quote and m.quote in turn.question:
                self.active[m.number] = turn
        self.active = {n:t for n,t in self.active.items() if self.valid(t)}
        if self.structured and snapshot:
            last = snapshot[-1]
            state = last.memory.state if last.memory else None
            if state and self.strategy != "baseline":
                from .task_state import restore
                self.state = restore(state, self.allowed, self.blocked)
            elif last.run_id in allowed and state and not self.blocked.intersection(
                    (*state.sources.values(), *state.depends)):
                self.state = state
                self.state_origin = last

    def valid(self, t):
        e = t.memory.event if t.memory else None
        return t.run_id not in self.blocked and not (e and self.blocked.intersection(e.depends))

    def bind(self, owner, history, independent):
        self.owner = owner
        self.independent = independent
        self.visible = {owner.order[t.run_id] for t in history}
        extra = [n for n in self.active if n not in self.visible][-4:]
        self.visible.update(extra)
        self.origins = [self.active[n] for n in extra]
        self.context = {}
        # Baseline inherits the entire prior turn. Other arms inherit only exposed state origins.
        if self.state_origin and self.state.fields:
            self.origins.append(self.state_origin)
        if extra:
            self.context["有效非驻留约定"] = {n:self.active[n].memory.quote for n in extra}
        focus = getattr(owner, "focus", None)
        choice = getattr(owner, "basis_choice", None)
        if choice is not None:
            self.context["指代提示"] = ("按已核验金额选择的口径为" + choice.basis + "，写入目标事实 basis，重新查报。"
                                    if choice.basis else "历史金额无法唯一确定口径，请澄清，勿猜测。")
            if owner.inputs:
                owner.inputs.roles.clear()
        elif focus and focus.unresolved:
            self.context["指代提示"] = "无法确定指代，请按明确线索回读或澄清，勿代入其他对象。"
        elif focus and focus.confirm_main:
            self.context["指代提示"] = "仅在原问另有线索确认主线时使用主线，不能当作最近一笔，否则请澄清。"
        if getattr(owner, "inputs", None):
            owner.inputs.present(self)
            return
        if self.structured and self.state.fields and not independent:
            fields = {k:v for k,v in self.state.fields.items() if k != "documents"}
            if focus and focus.requested is not None and "main" not in focus.requested:
                fields = {k:v for k,v in fields.items() if k == "preference"}
            if self.strategy != "baseline":
                self.origins.extend(self.allowed[rid] for rid in {self.state.sources[k] for k in fields})
            # Document ids remain in storage, not in the prompt.
            if fields:
                self.context["上次任务"] = fields

    def instructions(self):
        text = ("有效非驻留约定也可作为 memory_target。可选 memory_delta 对象含 transition"
                "(follow延续/switch换题/temporary临时)、scope(session/topic/turn)和 uses"
                "(本轮实际依赖的约定原轮号数组)。临时请求不更改长期约定。")
        if self.structured:
            text += "可增量填写 topic、objective、preference，逐字摘录本轮原话，空串清除，未变省略。"
        if self.scoped:
            text += ("分开判断 use_state（本轮是否依赖上次任务）与 transition（下轮主任务）。"
                     "换题也可沿用条件。独立提问且未表明是否换题时省略 transition，保留主任务。")
        return text

    def decision(self):
        d = self.delta
        hold = d.scope == "turn" or d.transition == "temporary"
        if (self.scoped and self.state.fields and "transition" not in d.model_fields_set
                and (d.use_state is False or (d.use_state is None and self.independent))
                and not any(k in d.model_fields_set for k in ("topic", "preference", "objective"))):
            hold = True
        return dict(policy=self.strategy, use_state=d.use_state,
                    transition=d.transition, hold=hold, restored=self.restored,
                    corrected=self.corrected, explicit="transition" in d.model_fields_set)

    def propose(self, raw):
        try:
            proposal = Delta.model_validate(raw)
        except ValidationError:
            return False
        if any(x and x not in self.owner.question for x in
               (proposal.topic, proposal.objective, proposal.preference)):
            return False
        if not set(proposal.uses) <= self.visible.intersection(self.active):
            return False
        self.delta = proposal
        return True

    def message(self):
        data = dict(self.context)
        if self.scoped and self.delta.use_state is False:
            data.pop("上次任务", None)
        if self.delta.model_fields_set:
            data["本轮建议"] = self.delta.model_dump(exclude_unset=True)
        if self.target:
            data["待核对编辑轮号"] = self.target
        return ("\n会话线索（非证据，冲突时回读或澄清）：" +
                json.dumps(data, ensure_ascii=False)) if data else ""

    def tools(self, edit, target):
        self.target = target
        owner = self.owner

        def edit_core_memory(action: Literal["pin", "replace", "forget", "unpin"],
                             quote: str = "", old_turn: int = 0) -> str:
            """新增用 pin，更新用 replace，撤销用 forget，取消常驻用 unpin。可编辑有效非驻留约定。
            quote 逐字摘录当前用户原话，最多80字。更新或撤销填原轮号 old_turn。"""
            if self.pending:
                return "已有待提交编辑。"
            if self.delta.scope == "turn" or self.delta.transition == "temporary":
                return "临时请求不修改长期约定。"
            old = self.active.get(old_turn)
            if action != "pin" and (not old or old_turn not in self.visible):
                return "目标不可见或已失效。"
            if action in ("replace", "forget") and self.target != old_turn:
                return "目标冲突，需重新核对原话。"
            if action == "pin" and (old_turn or self.target):
                return "新增不能替换其他约定。"
            if action in ("pin", "replace"):
                if not quote.strip() or len(quote)>80 or quote not in owner.question:
                    return "请逐字摘录本轮约定，限80字。"
                if any(t.memory.quote == quote for t in self.active.values()):
                    return "已有相同约定。"
            else:
                quote = ""
            self.pending = (action, old.run_id if old else None, quote)
            return "交付后生效。"

        def reconcile_memory(source_turn: int = 0, anchor: str = "", duplicate_turn: int = 0,
                             transition: Literal["follow", "switch", "temporary"] | None = None) -> str:
            """纠正本轮主题转换或编辑目标。改目标需原问和旧约定共有的唯一原文 anchor，再调编辑。
            合并完全重复约定时指定保留的 source_turn 和移除的 duplicate_turn。不改财务事实。"""
            if self.corrected or self.pending:
                return "本轮已有修订或待提交编辑。"
            if duplicate_turn and (transition or not edit):
                return "整合需明确编辑意图，不能同时修改话题。"
            if source_turn or duplicate_turn:
                old = self.active.get(source_turn)
                if not old or source_turn not in self.visible:
                    return "无可见来源。"
                if duplicate_turn:
                    other = self.active.get(duplicate_turn)
                    if (not other or duplicate_turn not in self.visible or old == other or
                            old.memory.quote != other.memory.quote or self.scope(old) != self.scope(other)):
                        return "仅可合并同作用域、逐字相同的不同来源。"
                    self.pending = ("merge", other.run_id, "")
                elif (edit and anchor.strip() and anchor in owner.question and
                      [n for n,t in self.active.items() if anchor in t.memory.quote] == [source_turn]):
                    self.target = source_turn
                else:
                    return "缺少唯一原文依据，请澄清。"
            elif not transition:
                return "请提供修订内容。"
            if transition:
                self.delta = self.delta.model_copy(update={"transition": transition})
            self.corrected = True
            return "已修订本轮建议。"

        functions = [edit_core_memory] if edit else []
        if self.mode == "agent" and (edit or self.active or self.state.fields or self.delta.model_fields_set):
            functions.append(reconcile_memory)
        if self.strategy == "recover" and self.mode == "agent" and (
                self.state.fields or any(t.memory and t.memory.state for t in owner.available.values())):
            from .task_state import recovery_tool
            functions.append(recovery_tool(self))
        return tuple(StructuredTool.from_function(f) for f in functions)

    @staticmethod
    def scope(turn):
        return turn.memory.event.scope if turn.memory.event else "session"

    def finish(self, turn, meta, delivery, codes):
        action, old, quote = self.pending or ("none", None, "")
        if action == "pin" and len(self.owner.core) == 2:
            # Eviction affects residency only. Keep the older agreement editable.
            old = next(iter(self.owner.core.values()))
        deps = {self.active[n].run_id for n in self.delta.uses}
        # Propagate explicitly declared parent influences across multiple versions.
        for n in self.delta.uses:
            parent = self.active[n].memory.event
            if parent:
                deps.update(parent.depends)
        if action in ("replace", "forget", "merge"):
            deps.discard(old)
        expired = set()
        if self.delta.transition == "switch" and self.delta.scope != "turn":
            expired.update(t.run_id for t in self.active.values() if self.scope(t) == "topic")
        if self.delta.transition == "temporary" or self.delta.scope == "turn":
            expired.add(turn.run_id)
        kind = {"pin":"add", "replace":"update"}.get(action, action)
        scope = self.delta.scope
        if action == "replace" and "scope" not in self.delta.model_fields_set:
            scope = self.scope(self.active[self.target])
        event = Change(action=kind, scope=scope, transition=self.delta.transition,
                       expired=tuple(sorted(expired)), depends=tuple(sorted(deps)), corrected=self.corrected)
        invalidated = expired | ({old} if action in ("replace", "forget", "merge") else set())
        if self.strategy != "baseline":
            from .task_state import reduce_state
            state = reduce_state(self.state, turn, self.delta, delivery, codes, self.task, deps,
                                 invalidated, self.decision()["hold"])
        else:
            state = self.state.project(turn.run_id, self.delta, delivery, codes, self.task, deps) if self.structured else None
        if state and (set(state.depends) | set(state.sources.values())) & invalidated:
            state = SessionState()
        return meta.model_copy(update=dict(event=event,state=state,quote=quote,removed=old,
                                           retire=action in ("replace","forget","merge")))
