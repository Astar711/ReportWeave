"""授权后的任务投影与按角色绑定。目录仅公开可用字段，不把用户原话当年报证据。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .focus import requested_roles
from .managed import ordinal
from .session import FocusItem


class MemoryRead(BaseModel):
    """一个事实使用一个角色下的一项，序号按原始交付顺序，从 1 开始。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    role: Literal["main", "recent"]
    item: int | None = Field(default=None, ge=1, le=8)
    year: int | None = Field(default=None, ge=1000, le=9999)
    shift: int | None = Field(default=None, ge=-100, le=100)
    metric: str | None = Field(default=None, min_length=1, max_length=100)
    basis: Literal["合并", "母公司"] | None = None
    report_year: int | None = None
    unit: str | None = None


READS = TypeAdapter(list[MemoryRead])


def dimensions(turn):
    """旧数据仅回退到可确认的单一事实，不把分列存储的数组任意拼接。"""
    m = turn.memory
    if m.targets:
        return m.targets
    if m.single_fact:
        code, year, metric, basis = m.single_fact
        return (FocusItem(code=code, year=year, metric=metric, basis=basis),)
    return ()


def preference(question, local):
    """仅控制预载。信号不确定时提供候选，允许 QU 继续按目录补读。"""
    if ordinal(question):
        return set()
    roles = requested_roles(question)
    if roles:
        return roles
    if local.facts and not local.ambiguities:
        return set()
    if len(question) <= 16 and any(x in question for x in ("谢谢", "多谢", "辛苦", "你好")):
        return set()
    return {"main", "recent"}


class MemoryInputs:
    """每次请求重新从授权来源构造角色，共享两个状态时按源轮去重。"""

    def __init__(self, owner, mode, local):
        self.owner, self.mode = owner, mode
        self.bound = set()
        self.roles = {k:t for k,t in owner.focus.roles.items() if t.memory and dimensions(t)}
        self.preload = ({"main", "recent"} if mode == "direct" else
                        preference(owner.question, local) if mode == "adaptive" else set())

    def present(self, life):
        """已展示的值继承源轮，单纯的授权目录只列角色和可用维度。"""
        trace = self.owner.trace.data
        trace.update(input_policy=self.mode, catalog=[], preload=[], bound=[])
        focus = self.owner.focus
        if focus.unresolved or (focus.requested and not focus.requested.issubset(self.roles)):
            # 同时关闭目录与解析，模型不能通过盲填另一角色来绕过缺失来源。
            self.roles.clear()
            self.preload.clear()
        elif self.mode == "catalog" and focus.requested is not None:
            # 主线与最近焦点可能同源，保留等价别名，不重复绑定权限。
            selected = set(focus.ids())
            self.roles = {k:t for k,t in self.roles.items() if t.run_id in selected}
        for role, turn in self.roles.items():
            n = turn.memory.number
            rows = [t.model_dump(exclude_none=True) for t in dimensions(turn)]
            if role in self.preload:
                life.context[role] = dict(turn=n, targets=rows)
                trace["preload"].append(n)
                life.origins.append(turn)
            else:
                life.context[role] = dict(turn=n, fields=[list(r) for r in rows])
                trace["catalog"].append(n)
        # 约定与任务分开，不能因为换了财务目标就丢失有效偏好。
        for name in ("preference", "unresolved", "objective", "topic"):
            if name != "preference" and "main" not in self.preload:
                continue
            source = self.owner.available.get(life.state.sources.get(name))
            if source and name in life.state.fields:
                life.context[name] = life.state.fields[name]
                life.origins.append(source)

    def instructions(self):
        """给 QU 描述可选的继承操作，不强求再调用一次模型。"""
        return (" session 中 main 是主任务，recent 是最近有效财务焦点。targets 是成组维度，fields 仅为目录。"
                "独立问题正常给 facts。追问可用顶层 memory_read 数组补齐 facts，每项含 role(main/recent)，"
                "多目标必须给 item(从1起)，可指定 year 或 shift(相对财年增量)、metric、basis、unit、report_year。"
                "按顺序追加，事实ID为f1起。不得猜目录中的值。无明确来源则查历史或澄清。")

    def resolve(self, data):
        """用首次授权快照补齐事实，校验成功前不改变来源追踪或会话。"""
        requests = READS.validate_python(data.pop("memory_read", []))
        if not requests:
            return set()
        facts = data.setdefault("facts", [])
        if len(requests) > 16 or not isinstance(facts, list) or data.get("ambiguities"):
            raise ValueError("记忆读取数量、事实或歧义冲突")
        bound = set()
        for read in requests:
            turn = self.roles.get(read.role)
            if not turn or not self.owner.lifecycle.valid(turn):
                raise ValueError("没有可用的记忆来源，请回读或澄清")
            items = dimensions(turn)
            if (len(items) != 1 and not read.item) or (read.item or 1) > len(items):
                raise ValueError("请指定唯一的目标序号或澄清")
            if read.year is not None and read.shift is not None:
                raise ValueError("不能同时指定财年和相对变化")
            item = items[(read.item or 1)-1]
            # 来源报告仅按本轮明确要求指定，不能把财年变化误解为沿用旧版年报。
            facts.append(dict(id=f"f{len(facts)+1}", stock_code=item.code, metric=read.metric or item.metric,
                              basis=read.basis or item.basis, year=read.year or item.year + (read.shift or 0),
                              source=self.owner.question, unit=read.unit, report_year=read.report_year))
            bound.add(turn.run_id)
        return bound

    def commit(self, bound):
        """已绑定的维度会显示在 Agent 的任务要求里，无论是否申报均继承权限。"""
        self.bound = bound
        origins = self.owner.lifecycle.origins
        origins.extend(self.owner.available[r] for r in sorted(bound - {t.run_id for t in origins}))
        self.owner.trace.data["bound"] = sorted(self.owner.trace.numbers(bound))
