"""确定性核验先行，独立语义评审可选。每次请求独立保存候选与探索记录。"""

from typing import TYPE_CHECKING, Protocol

from pydantic import ValidationError

from reportweave.application.answering.assembler import Delivery, assemble
from reportweave.domain.report_scope import ReportScope
from reportweave.application.verification.contracts import VerificationIssue, VerificationResult
from reportweave.application.verification.evidence import check_lineage, check_amounts, check_evidence, collect_directory, collect_evidence, unavailable_ids, comparative_rows
from reportweave.application.verification.judge import ModelJudge
from reportweave.application.verification.manual import resolve_materials
from reportweave.application.verification.requirements import revise
from reportweave.domain.answers import Answer
from reportweave.domain.requirements import TaskRequirements

if TYPE_CHECKING:
    from reportweave.agent.runtime.loop import RunResult


class AnswerVerifier(Protocol):
    """核验策略接口，允许应用层替换具体实现。"""

    def verify(self, task: TaskRequirements, answer: Answer, run: "RunResult",
               scope: ReportScope) -> VerificationResult:
        """对照任务要求、运行轨迹和授权范围，判断候选回答能否交付。"""
        ...


def _prepare_delivery(answer, task, materials, proofs):
    """只在可独立复原的数值比较中替换不可靠正文，其他问题仍交由模型纠正。"""
    delivery = assemble(answer, task, materials, proofs=proofs)
    if (delivery.computation_records and not delivery.blocked and not materials
            and not answer.unavailable and not task.semantic_requirements
            and check_amounts(answer, delivery.calculations)):
        # 原文、限制与额外派生数全部丢弃。事实引用、可比性和最终评审仍须通过。
        delivery = assemble(answer, task, materials, proofs=proofs, facts_only=True)
    return delivery


class DefaultAnswerVerifier:
    """先执行可确定的规则检查，全部通过后再按需调用独立评审。"""

    def __init__(self, judge: ModelJudge | None = None):
        """注入可选评审器，未提供时只执行程序核验。"""
        self.judge = judge

    def verify(self, task: TaskRequirements, answer: Answer, run: "RunResult",
               scope: ReportScope) -> VerificationResult:
        """汇总本轮可修正的问题，交给 Loop 统一反馈。"""
        # 从实际工具回执建立依据，不能只信模型填入的引用。
        hits = collect_evidence(run, scope)
        errors = check_evidence(answer, hits, scope)
        facts = {fact.id: fact for fact in answer.facts}
        try:
            materials = resolve_materials(task, answer, run, scope)
        except ValueError as exc:
            return VerificationResult.problem("invalid_review", str(exc))
        if materials and not facts.keys() <= {r.id for r in task.facts}:
            errors.append("人工复查交付只接受任务中列明的事实")
        missing = answer.unavailable | answer.pending_ids
        # 先核实缺失声明，防止模型通过标记缺失跳过用户要求。
        if answer.unavailable and not answer.unavailable <= unavailable_ids(task, run, scope):
            errors.append("缺项未得到授权范围或实际检索结果确认")
        for req in task.facts:
            if req.id in missing:
                continue
            # ID 只负责定位，仍需核对指标、财年、单位及来源年报所属公司。
            fact = facts.get(req.id)
            if (not fact or fact.metric != req.metric or fact.year != req.year
                    or (req.unit and fact.unit != req.unit)
                    or not any(r.stock_code == req.stock_code and r.report_year >= req.year
                               and (req.report_year is None or r.report_year == req.report_year)
                               and r.document_version_id == fact.citation.document_version_id
                               for r in scope.reports)):
                errors.append(f"缺少 {req.id} {req.stock_code} {req.year} 年{req.metric}的匹配证据。"
                              f"按任务 ID 绑定 year={req.year}，单位={req.unit or '按原文'}，"
                              f"来源年报={req.report_year or '须包含该财年列'}，勿互换事实 ID。")
        # 集合差集得到仍需展示的事实。若缺项导致不足两个数据点，允许省略图表。
        required = {r.id for r in task.facts} - missing
        insufficient = bool(missing) and len(required) < 2
        if "table" in task.deliverables and (required or not missing) and (not answer.table or not required <= set(answer.table)):
            errors.append("表格未覆盖要求的事实")
        if "chart" in task.deliverables and not insufficient and (not answer.chart or not required <= set(answer.chart.fact_ids)
                or (task.chart_type and answer.chart.kind != task.chart_type)):
            errors.append("图型或图表数据不满足要求")
        if not errors:
            try:
                # 试组装会重算差额或增长率，并检查图表配置；结果用于核对正文金额。
                proofs = comparative_rows(answer, task, hits, scope)
                delivery = _prepare_delivery(answer, task, materials, proofs)
                errors.extend(check_lineage(answer, delivery, task, proofs))
                if task.comparisons:
                    # 金额检查、语义评审和实际交付必须针对同一份正文。
                    checked = answer.model_copy(update={"text": delivery.text, "limitations": ()})
                    errors.extend(check_amounts(checked, delivery.calculations))
                else:
                    errors.extend(check_amounts(answer, delivery.calculations))
            except ValueError as exc:
                errors.append(str(exc))
        # 保序去重后一次反馈所有已发现的问题，规则不通过时跳过模型评审。
        if errors:
            return VerificationResult(status="repair", issues=tuple(
                VerificationIssue(code="incomplete", message=e) for e in dict.fromkeys(errors)))
        if self.judge:
            # 评审实际交付的程序计算与说明，避免要求模型另造派生事实。
            if task.comparisons:
                answer = checked
            evidence = (*hits.values(), *(m.source for m in materials))
            directory = collect_directory(run, scope)
            if directory is not None:
                return self.judge(task, answer, evidence, directory=directory)
            return self.judge(task, answer, evidence)
        return VerificationResult(status="pass")


class Review:
    """由 TurnExecutor 为每次运行创建，Loop 只依赖回调返回的决策。"""

    def __init__(self, task: TaskRequirements, scope: ReportScope, verifier: AnswerVerifier):
        """保存本次运行的任务与权限，供同一轮运行中的多次核验复用。"""
        self.task = task
        self.scope = scope
        self.verifier = verifier
        self.delivery: Delivery | None = None

    def __call__(self, run: "RunResult") -> VerificationResult:
        """以 review(candidate) 的形式接收 Loop 的候选结果，返回核验决策。"""
        # 兼容 Markdown 包裹的 JSON、裸 JSON 对象和普通文本。
        text = run.answer or ""
        if text.startswith("```json") and text.endswith("```"):
            text = text[7:-3].strip()
        try:
            answer = Answer.model_validate_json(text) if text.startswith("{") else Answer(text=text)
        except ValidationError as exc:
            # 只反馈有限的字段位置与错误类型，不回传输入正文、异常上下文或堆栈。
            errors = exc.errors(include_input=False, include_context=False, include_url=False)
            for error in errors:
                for field in ("table", "chart.fact_ids"):
                    if error["msg"].startswith(f"Value error, {field} 只允许") or error["loc"][:1] == (field,):
                        return VerificationResult.problem("invalid_answer",
                            f'{field} 必须仅包含 facts 中已有且不重复的 id，例如 ["f1","f2"]。'
                            '删除表头、行文本、金额和计算结果，保留已核验事实，无需重新搜索。')
                if error["type"] == "decimal_parsing":
                    return VerificationResult.problem("invalid_answer", "facts.value 请填纯十进制数，不含千位逗号和单位，quote 保持原文。")
            fields = [f"{'.'.join(map(str, e['loc']))[:80] or 'answer'} ({e['type']})" for e in errors[:4]]
            return VerificationResult.problem("invalid_answer", "请按回答契约修正字段与引用：" + "、".join(fields))
        # 即使本次候选要补查，探索目标的修订记录也会延续到下一次核验。
        self.task = revise(self.task, answer.revisions)
        decision = self.verifier.verify(self.task, answer, run, self.scope)
        # Loop 接收决策，TurnExecutor 只从通过核验的候选中取得交付内容。
        if decision.status == "pass":
            materials = resolve_materials(self.task, answer, run, self.scope)
            proofs = comparative_rows(answer, self.task, collect_evidence(run, self.scope), self.scope)
            self.delivery = _prepare_delivery(answer, self.task, materials, proofs)
        return decision
