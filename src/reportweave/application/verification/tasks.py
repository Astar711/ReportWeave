"""将提取结果绑定到原问，按任务选择检查与修复方式。"""

import json
import operator
import re
from dataclasses import dataclass, field
from decimal import Decimal

from reportweave.agent.workflows.quick import DIRECTORY
from reportweave.domain.requirements import Claim
from reportweave.domain.finance.comparison import SCALES
from reportweave.domain.finance.display import money_display
from reportweave.domain.finance.disclosures import bind_disclosure

AMOUNT = re.compile(r"(不超过|不低于|至少|超过|高于|低于|不足|大于|小于|等于|为|是|>=|<=|≥|≤|>|<|=)\s*"
                    r"(-?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?)\s*(亿元|万元|千元|元)")
OPS = {operator.le: ("不超过", "<=", "≤"), operator.ge: ("不低于", "至少", ">=", "≥"),
       operator.gt: ("超过", "高于", "大于", ">"), operator.lt: ("低于", "不足", "小于", "<"),
       operator.eq: ("等于", "是", "为", "=")}


def classify(task):
    """保持原问与事实 ID，兼容旧提取器未给出类型的结果。"""
    q = task.original_question
    facts = tuple(f.model_copy(update={"kind": "text"}) if f.metric in (
        "公司负责人", "法定代表人", "董事长", "实际控制人") else f for f in task.facts)
    facts = tuple(f.model_copy(update={"kind": "text", "metric": "公司负责人"})
                  if "公司负责人" in f.metric and "公司负责人" in q else f for f in facts)
    # 单企业、单指标的明确连续区间可以确定性补全年份，保留已有事实 ID。
    span = re.search(r"((?:19|20)\d{2})年?\s*[至到~—-]\s*((?:19|20)\d{2})年", q)
    if (span and facts and not task.claims and not task.comparisons and task.deliverables
            and all(f.kind == "numeric" and not f.report_year for f in facts)
            and len({(f.stock_code, f.metric, f.unit) for f in facts}) == 1):
        start, end = map(int, span.groups())
        present = {f.year: f for f in facts}
        if 0 < end - start <= 20 and len(present) == len(facts) and set(present) <= set(range(start, end + 1)):
            for year in range(start, end + 1):
                key = f"year_{year}"
                if year not in present and all(f.id != key for f in facts):
                    present[year] = facts[0].model_copy(update={"year": year, "id": key, "source": q})
            facts = tuple(present[y] for y in sorted(present))
    # 财年不等于取数年报。只有原问明确指定原报、来源或历史范围时才保留该约束。
    if (task.answer_mode is None and len(facts) == 2 and len(task.comparisons) == 1 and task.comparisons[0].operation == "growth"
            and len({(f.stock_code, f.metric) for f in facts}) == 1
            and len({f.year for f in facts}) == 2
            and all(f.report_year in (None, f.year) and str(f.year) in q and f.metric in q for f in facts)
            and re.search("同比|增长率", q)
            and not re.search("年报|报告|原报|原始|原列|披露|调整|重述|当年|各年|当期|分别按|此前|上述|上文|沿用|口径不变", q)):
        facts = tuple(f.model_copy(update={"report_year": None}) for f in facts)
    kinds = set(task.operations) | {f.kind for f in facts}
    claims = task.claims
    amounts = list(AMOUNT.finditer(q))
    if re.search("不是|并非|不高于|不大于|不小于|不少于|不多于|不等于|约|左右|大概|接近", q):
        amounts, claims = [], ()
    numeric = [f for f in facts if f.kind == "numeric"]
    if len(amounts) == 1 and len(numeric) == 1 and re.search("吗|是否|对不对|正确|有误", q):
        claims = (Claim(fact_id=numeric[0].id, source=q),)
    if not facts and DIRECTORY.fullmatch(q):
        kinds.add("directory")
    if not amounts:
        # 文本主张仍交给语义评审，禁止从引用数字猜测用户金额。
        claims = ()
    if claims or amounts and re.search("吗|是否|对不对|正确|有误", q):
        kinds.add("verify")
    if task.comparisons or re.search("计算.*(?:增长率|差额|毛利率|净利率|资产负债率)", q):
        kinds.add("calculate")
    # QU 已给出结构化数值任务时，“分析”也可能是历史项目名的一部分。
    # 仍保留明确的分析指令、解释要求和 QU 声明的 analyze 操作。
    if (re.search("解释|为什么|原因|风险|建议|评价", q)
            or "分析" in q and (task.answer_mode != "structured" or not numeric
                               or re.search(r"(?:^|请|并|再|需要|要求|帮我|[，。；、])\s*分析", q))):
        kinds.add("analyze")
    if task.semantic_requirements and not kinds:
        kinds.add("analyze")
    # 引用和访问范围是约束，不能仅凭它们增加独立的目录或文本任务。
    if task.answer_mode is None and numeric and len(numeric) == len(facts):
        if not re.search("目录|哪些年报|哪些公司|可查年度|年报清单|列出.*年报", q):
            kinds.discard("directory")
        if not re.search("引用原文|摘录|逐字|原文内容|说明原因|解释|分析|描述", q):
            kinds.discard("text")
        if not claims and not re.search("是否|判断|核实|核对|正确|有误|吗", q):
            kinds.discard("verify")
    outputs = task.deliverables
    # table 引用数值事实 ID。非数值目录由正文展示，显式排版要求仍由语义评审检查。
    if not numeric and "directory" in kinds and not re.search("表格|制表|表形式", q):
        outputs = outputs - {"table"}
    semantic = task.semantic_requirements
    if task.answer_mode == "structured" and not semantic and re.search("引用原文|摘录|逐字", q):
        semantic = (q,)
    facts = tuple(bind_disclosure(f, q, single=len(facts) == 1) for f in facts)
    normalized = task.model_copy(update=dict(facts=facts, operations=frozenset(kinds),
                                             claims=claims, deliverables=outputs, semantic_requirements=semantic))
    display = money_display(normalized)
    if display:
        # QU 可能把用户的展示单位填到事实字段。仅在原问明确要求换算时解除该同名约束。
        req, = facts
        if req.unit == display.unit:
            req = req.model_copy(update={"unit": None})
        normalized = normalized.model_copy(update={"facts": (req,), "operations": frozenset({"numeric"})})
    return normalized.model_copy(update={"operations": normalized.execution_operations})


def matches_basis(task, req, basis):
    """显式口径按事实绑定。未指定口径的普通查询不能因检索顺序而取到母公司列。"""
    if req.basis:
        return req.basis == basis
    if "母公司" in task.original_question:
        return "合并" not in task.original_question and basis == "母公司"
    if "合并" in task.original_question:
        return basis == "合并"
    return basis != "母公司"


def check_text(task, answer, scope):
    """按来源年报绑定实体，负责人姓名须紧随职位，避免错认同段的会计负责人。"""
    values = {x.id: x for x in answer.text_facts}
    required = {r.id for r in task.facts if r.kind == "text"}
    if not values.keys() <= required:
        return ["文本事实 ID 未对应任务"]
    errors = []
    for req in task.facts:
        if req.kind != "text" or req.id in answer.unavailable:
            continue
        item = values.get(req.id)
        refs = (item.citation,) if item else answer.citations
        docs = {r.document_version_id for r in scope.reports
                if r.stock_code == req.stock_code and r.report_year == (req.report_year or req.year)}
        doc = next(iter(docs)) if len(docs) == 1 else None
        for ref in refs:
            if ref.document_version_id != doc:
                continue
            quote = re.sub(r"\s+", "", ref.quote)
            # 对短实体只剥离当前任务的精确字段名，且必须与原文中的字段值一致。
            label = re.escape(re.sub(r"\s+", "", req.metric))
            prefix = rf"{label}[为是：:]*"
            m = re.search(rf"(?:^|[、，,。；;|]){prefix}([^、，,。；;|]{{1,64}})(?=[、，,。；;|]|$)", quote)
            role = req.metric.endswith(("负责人", "代表人", "董事长", "控制人", "秘书", "总经理"))
            # 普通叙述中出现字段名不意味着整句就是实体值，仅对明确键值结构做强绑定。
            if role or (m and (re.search(label + r"[为是：:]", quote) or
                              (item and item.value.startswith(req.metric)))):
                if not m or m[1] not in answer.text:
                    continue
                if item:
                    value = re.sub(r"\s+", "", item.value)
                    if value != m[1] and not re.fullmatch(prefix + re.escape(m[1]), value):
                        continue
            elif not item or item.value not in quote or item.value not in answer.text:
                continue
            break
        else:
            errors.append(f"文本事实 {req.id} 需用 text_facts 提交原文实体、角色及对应年度引用")
    return errors


def resolve_claims(task, answer):
    """根据原问中的比较关系重算；证据和事实绑定仍须通过普通核验。"""
    facts = {f.id: f for f in answer.facts}
    for claim in task.claims:
        matches = list(AMOUNT.finditer(claim.source))
        fact = facts.get(claim.fact_id)
        if len(matches) != 1 or not fact or fact.unit not in SCALES:
            if claim.fact_id in answer.unavailable | answer.pending_ids:
                continue
            raise ValueError(f"主张 {claim.fact_id} 缺少唯一可验证的金额或操作数，需补证或澄清")
        symbol, value, unit = matches[0].groups()
        op = next(fn for fn, symbols in OPS.items() if symbol in symbols)
        expected = Decimal(re.sub("[,，]", "", value)) * SCALES[unit]
        verdict = "正确" if op(fact.value * SCALES[fact.unit], expected) else "有误"
        if (task.can_render and len(answer.facts) == 1 and not answer.text_facts
                and not re.search("为什么|解释|分析|原因|引用原文|摘录|逐字|约为|大约|左右|是否不|并且|以及", task.original_question)):
            return answer.model_copy(update={"text": (
                f"{verdict}。{task.facts[0].stock_code} {fact.year} 年{fact.basis or ''}"
                f"{fact.metric}为 {fact.value:f}{fact.unit}（PDF 第{fact.citation.pdf_page}页）。")})
        if len(task.claims) > 1:
            # 多主张逐项绑定，不能凭正文中出现一次“正确”通过。
            if not re.search(re.escape(claim.source) + r"[”」\s：:，,]*" + verdict, answer.text):
                raise ValueError(f"判断冲突，逐项按原问片段加判断输出，{claim.fact_id} 应为{verdict}")
        elif not re.match(r"^[*\s]*" + verdict + r"(?=$|[\s*。！,，：:])", answer.text):
            raise ValueError(f"判断冲突，{claim.fact_id} 对应主张应为{verdict}，仅修正结论")
    return answer


def issue_code(message):
    """按错误原因选择反馈，不把所有失败归入缺证。"""
    for token, code in (("口径", "basis"), ("文本事实", "text_binding"), ("引用", "citation_error"),
                        ("判断冲突", "claim"), ("金额", "amount"), ("计算", "calculation"),
                        ("证据", "missing_evidence"), ("图", "chart"), ("表格", "table")):
        if token in message:
            return code
    return "incomplete"


@dataclass
class TaskState:
    """仅在本轮内维护核验结果，评估日志不记录原问、姓名和金额。"""

    route: str = "agent"
    stages: list = field(default_factory=list)
    attempts: list = field(default_factory=list)
    verified: set = field(default_factory=set)
    evidence: set = field(default_factory=set)
    computations: tuple = ()
    conflicts: tuple = ()
    harness: list[dict] = field(default_factory=list)

    def feedback(self, decision, task, guards):
        """只向本轮模型返回进度与修复策略，不能授予新权限。"""
        self.conflicts = tuple(i.code for i in decision.issues)
        actions = {
            "invalid_answer": "仅修正结构，复用已有证据",
            "text_binding": "核对职位和原文，修正 text_facts",
            "claim": "按已核验金额更正判断",
            "amount": "仅在 citation.quote 保留完整原行，正文删除未绑定的比较列和额外金额，勿重搜",
            "calculation": "检查公式、操作数和单位，交由脚本重算",
            "basis": "检查原报与比较列，必要时查会计政策变更附注",
            "missing_evidence": "仅补查缺少的证据，条件不明先澄清",
        }
        return json.dumps(dict(
            **decision.model_dump(mode="json"), goals=sorted(task.active_goals),
            verified=sorted(self.verified), evidence_count=len(self.evidence),
            # 动态模式的实时余额在下一次组装时刷新，旧反馈不能重复声明硬上限为可用余额。
            **({} if self.harness else dict(
                remaining_tools=guards.tool_limit - guards.tool_calls,
                remaining_calls=guards.context.max_model_calls - guards.model_calls,
            )),
            actions=[actions.get(code, "根据具体缺项修复，已有证据无需重搜") for code in self.conflicts],
        ), ensure_ascii=False)


    def record(self, task, run, result, count):
        """保存决策快照与错误类别，避免泄露原始模型反馈。"""
        self.attempts.append(dict(status=result.status, issues=[i.code if i.code in {
                                      "amount", "claim", "text_binding", "invalid_answer", "calculation",
                                      "basis", "missing_evidence", "missing_requirement", "citation_error",
                                      "wrong_company", "wrong_year", "wrong_amount", "incomplete", "chart",
                                      "table"} else "other" for i in result.issues],
                                  evidence=count, goals=len(task.active_goals), repairs=run.state.repairs,
                                  tools=run.state.tool_calls, verified=len(self.verified)))

    def snapshot(self, task):
        """输出可按阶段比较的非敏感诊断。"""
        return dict(**({"harness": self.harness} if self.harness else {}), route=self.route, answer_mode=task.answer_mode, structured=task.structured,
                    semantic_count=len(task.semantic_requirements), revision_count=len(task.revisions),
                    stages=self.stages, operations=sorted(task.operations), claims=len(task.claims),
                    source_constraints=[("unspecified" if f.report_year is None else
                                         "same_year" if f.report_year == f.year else "other_year")
                                        for f in task.facts],
                    facts=[f.kind for f in task.facts], formulas=[p.operation for p in task.comparisons],
                    attempts=self.attempts, calculations=len(self.computations),
                    evidence_count=len(self.evidence), ambiguities=len(task.ambiguities),
                    deliverables=sorted(task.deliverables))
