"""简单明确的约束用规则提取。复杂问法可注入结构化提取器，保留原话兜底。"""

from reportweave.observability import tracing as obs
import re
from collections.abc import Callable, Mapping, Sequence

from reportweave.agent.memory.session import SessionTurn
from reportweave.agent.memory.focus import PREVIOUS_YEAR, requested_roles
from reportweave.agent.memory.basis import history_condition
from reportweave.domain.requirements import ComparisonRequirement, FactRequirement, GoalRevision, TaskRequirements

METRICS = {"公司负责人": "公司负责人", "营业成本": "营业成本", "销售费用": "销售费用",
               "管理费用": "管理费用", "营业总收入": "营业总收入", "营收": "营业收入", "营业收入": "营业收入", "净利润": "净利润"}

# 调用方可注入模型提取器，输入为问题和已授权历史，输出统一为任务契约。
Extractor = Callable[[str, Sequence[SessionTurn]], TaskRequirements]


def standalone_query(question, local, companies):
    """仅用于控制预载，不把跨分句的共同出现直接写成验收事实。"""
    # 公司、财年和指标齐全也可能只给出了取数目标，口径仍由前文决定。
    if local.ambiguities or history_condition(question):
        return False
    if len(local.facts) == 1:
        return True
    if len(local.facts) > 1:
        # 多项必须各有明确原文和口径。不能仅凭两个公司共用一组年份、指标就抛弃历史。
        for fact in local.facts:
            name = (companies or {}).get(fact.stock_code)
            if not (fact.stock_code in fact.source or (name and name in fact.source)):
                return False
            if str(fact.year) not in fact.source or not re.search("合并|母公司", fact.source):
                return False
        return True
    # 公司与要求可能分处两个分句。只有单一且口径明确的自足问法可省掉旧任务。
    if (not re.search("[，,。；;]", question) or requested_roles(question)
            or "比较" in question):
        return False
    codes = set(re.findall(r"(?<!\d)\d{6}(?!\d)", question))
    codes.update(c for c, name in (companies or {}).items() if name and name in question)
    years = set(re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", question))
    metrics = {v for k, v in METRICS.items() if k in question}
    bases = {b for b in ("合并", "母公司") if b in question}
    return len(codes) == len(years) == len(metrics) == len(bases) == 1


def revise(task: TaskRequirements, edits: Sequence[GoalRevision]) -> TaskRequirements:
    """返回追加修订记录的新任务，保留原任务供追溯。"""
    # 只能修订探索项，无法通过 drop 删除用户要求。
    return task.model_copy(update={"revisions": task.revisions + tuple(edits)})


@obs.observed("requirements.extract")
def extract_requirements(question: str, history: Sequence[SessionTurn] = (), *,
                         companies: Mapping[str, str] | None = None,
                         extractor: Extractor | None = None) -> TaskRequirements:
    """提取本轮验收要求。注入提取器时优先使用其结果，否则走本地规则。"""
    question = question.strip()
    if extractor:
        task = extractor(question, history)
        # 当口径同时出现在 basis 和指标前缀时，只还原词表中存在的独立指标。
        normalized = []
        for fact in task.facts:
            if fact.kind == "numeric" and fact.basis and fact.metric.startswith(fact.basis):
                label = fact.metric.removeprefix(fact.basis).removeprefix("口径").lstrip("的 ")
                if label in METRICS:
                    fact = fact.model_copy(update={"metric": METRICS[label]})
            normalized.append(fact)
        task = task.model_copy(update={"facts": tuple(normalized)})
        # 核对原问及来源片段是否存在，片段存在本身不能证明语义正确。
        sources = [question, *(t.question for t in history), *(t.answer for t in history)]
        if task.original_question != question or any(not any(f.source in s for s in sources) for f in task.facts):
            raise ValueError("提取结果缺少有效来源")
        # 单一、明确的查询允许本地规则弥补空提取。复合或含糊的问题保留原有语义。
        # 角色模式下普通历史仅含约定或点名回读，不能把末条约定当成最近财务目标。
        if getattr(extractor, "structured_memory", False):
            history = ()
        elif hasattr(extractor, "relative_origin"):
            # 约定、显式回读和较早的命中都不能成为纯相对年份的隐式参照。
            history = tuple(t for t in history if t.run_id == extractor.relative_origin)
        if (not task.facts and not task.ambiguities and not task.comparisons
                and not re.search("分析|原因|风险|为什么|以及|还是|或是", question)):
            local = extract_requirements(question, history, companies=companies)
            if len(local.facts) == 1 and not local.ambiguities:
                task = task.model_copy(update={"facts": local.facts})
        # 只在原问明确指定唯一收入口径时纠正提取器的别名误归并。
        if "营业总收入" in question and "营业收入" not in question and "营收" not in question:
            task = task.model_copy(update={"facts": tuple(
                f.model_copy(update={"metric": "营业总收入"}) if f.metric == "营业收入" and "营业总收入" in f.source else f
                for f in task.facts
            )})
        # “某年年报中的 A 和 B 两个年度”明确区分了来源报告和财年列。
        task = _align_explicit_columns(task, question)
        # 纯相对追问只继承参照对象，避免把上一轮本身误当作新的比较要求。
        if history and PREVIOUS_YEAR.fullmatch(question):
            # 继承最近一次已交付的唯一事实维度，避免更早的检索命中覆盖刚切换的指标。
            last = history[-1]
            base = None
            if last.memory and last.memory.single_fact:
                code, year, metric, basis = last.memory.single_fact
                base = FactRequirement(id="f1", stock_code=code, year=year, metric=metric,
                                       basis=basis, source=question)
            elif not last.memory:
                prior = extract_requirements(last.question, companies=companies)
                if len(prior.facts) == 1:
                    base = prior.facts[0]
            if base and base.year > 1000:
                # 只回退指标所属年，不能沿用上一问指定的来源年报。
                target = base.model_copy(update={"year": base.year - 1, "report_year": None, "source": question})
                return TaskRequirements(original_question=question, facts=(target,), answer_mode=task.answer_mode, memory_edit=task.memory_edit,
                                        memory_target=task.memory_target,
                                        semantic_requirements=task.semantic_requirements)
        return task

    # 本地规则路径：补充用户直接给出的证券代码，统一常见指标别名。
    names = dict(companies or {})
    for code in re.findall(r"(?<!\d)\d{6}(?!\d)", question):
        names.setdefault(code, code)
    aliases = METRICS
    facts, unclear = [], []
    seen = set()
    # 先在分句内绑定公司、年度与指标，避免把不同公司的要求混在一起。
    parts = re.split(r"[，,；;。]|以及|和|与|、", question)
    for part in parts:
        codes = [c for c, n in names.items() if c in part or (n and n in part)]
        years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", part)
        metrics = {v for k, v in aliases.items() if k in part}
        if len(codes) == len(years) == len(metrics) == 1:
            key = (codes[0], int(years[0]), next(iter(metrics)))
            if key not in seen:
                seen.add(key)
                bases = [b for b in ("合并", "母公司") if b in part]
                facts.append(FactRequirement(id=f"f{len(facts)+1}", stock_code=key[0], year=key[1],
                                             metric=key[2], source=part, basis=bases[0] if len(bases)==1 else None))
    # 仅在年份与指标都唯一时共享修饰语，避免将不同子句做笛卡尔积。
    years = set(re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", question))
    metrics = {v for k, v in aliases.items() if k in question}
    codes = [c for c, n in names.items() if c in question or (n and n in question)]
    if len(codes) > 1 and len(years) == len(metrics) == 1:
        def position(code):
            """按公司名或代码首次出现的位置排序，保留用户指定的比较顺序。"""
            return min(question.index(s) for s in (code, names[code]) if s and s in question)

        facts = [FactRequirement(id=f"f{i}", stock_code=code, year=int(next(iter(years))),
                                 metric=next(iter(metrics)), source=question)
                 for i, code in enumerate(sorted(codes, key=position), 1)]
    # “2025 年年报中的 2024 年营收”只对应一个事实，两个年份的含义不同。
    disclosure = re.search(r"((?:19|20)\d{2})年年报.*?((?:19|20)\d{2})年", question)
    if disclosure and len(codes) == len(metrics) == 1:
        facts = [FactRequirement(id="f1", stock_code=codes[0], year=int(disclosure[2]),
                                 report_year=int(disclosure[1]), metric=next(iter(metrics)), source=question)]
    # 规则路径只在尚未取得事实时尝试继承上一问，无法确定时记录歧义。
    if "上一年" in question and not facts:
        prior = extract_requirements(history[-1].question, companies=names) if history else None
        if prior and len(prior.facts) == 1:
            base = prior.facts[0]
            facts.append(base.model_copy(update={"year": base.year - 1, "report_year": None, "source": question}))
        else:
            unclear.append("上一年的参照对象或年份不明确")
    # 同一公司两个财年的同一指标，按原问中的年份顺序拆成两项。
    if not disclosure and len(codes) == 1 and len(years) == 2 and len(metrics) == 1:
        facts = [FactRequirement(id=f"f{i}", stock_code=codes[0], year=int(year),
                                 metric=next(iter(metrics)), source=question)
                 for i, year in enumerate(sorted(years, key=question.index), 1)]
    # 要求绘图但未指定图型时，保留选图空间。
    kind = "line" if "折线图" in question else "bar" if "柱状图" in question else None
    outputs = set()
    if kind or re.search(r"绘图|画图|趋势图|图表", question):
        outputs.add("chart")
    if "表格" in question:
        outputs.add("table")
    pairs = []
    if len(facts) == 2 and all(f.metric != "公司负责人" for f in facts) and re.search("对比|比较|差额|增长率", question):
        operation = "difference" if "差额" in question else "growth" if "增长率" in question else "compare"
        left, right = facts
        # 增长率以右侧为基期，保证较早年份放在右侧。
        if operation == "growth" and left.year < right.year:
            left, right = right, left
        pairs.append(ComparisonRequirement(left=left.id, right=right.id, operation=operation))
    # 保留完整原问，避免规则没有覆盖的开放式要求被丢弃。
    return TaskRequirements(original_question=question, facts=tuple(facts), comparisons=tuple(pairs),
                            semantic_requirements=(question,), ambiguities=tuple(unclear),
                            deliverables=frozenset(outputs), chart_type=kind)


def _align_explicit_columns(task: TaskRequirements, question: str) -> TaskRequirements:
    """仅校正单一报告、单一指标、明确双年度且无运算方向歧义的展示任务。"""
    if len(task.facts) != 2 or task.comparisons or len({(f.stock_code, f.metric) for f in task.facts}) != 1:
        return task
    year = r"((?:19|20)\d{2})"
    reports = re.findall(year + r"\s*年(?:年度报告|年报)", question)
    periods = re.findall(year + r"年?\s*(?:和|与|、)\s*" + year + r"\s*(?:两个年度|两年|年度)", question)
    if len(reports) != 1 or len(periods) != 1:
        return task
    source = int(reports[0])
    years = tuple(map(int, periods[0]))
    if len(set(years)) != 2 or max(years) > source:
        return task
    # 年度集合正确时保留提取器的 ID 对应关系，否则按原问顺序修复重复财年。
    if {f.year for f in task.facts} == set(years):
        years = tuple(f.year for f in task.facts)
    facts = tuple(f.model_copy(update={"year": y, "report_year": source, "source": question})
                  for f, y in zip(task.facts, years, strict=True))
    return task.model_copy(update={"facts": facts})
