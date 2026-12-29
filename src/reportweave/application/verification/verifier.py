"""确定性核验先行，独立语义评审可选。每次请求独立保存候选与探索记录。"""

from reportweave.application.answering.grounded import generate, refusal
from .tasks import TaskState, check_text, issue_code, matches_basis, resolve_claims
from .submission import SearchUnavailable
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from pydantic import ValidationError

from reportweave.application.answering.assembler import Delivery, assemble
from reportweave.domain.report_scope import ReportScope
from reportweave.application.verification.contracts import VerificationIssue, VerificationResult
from reportweave.application.verification.disclosures import (
    check_disclosures, missing_version, unproved_parent, unsupported_claim, unsupported_policy,
)
from reportweave.application.verification.evidence import check_lineage, check_amounts, check_evidence, collect_directory, collect_evidence, unavailable_ids, comparative_rows
from reportweave.application.verification.judge import ModelJudge
from reportweave.application.verification.manual import resolve_materials
from reportweave.application.verification.requirements import revise
from reportweave.domain.answers import Answer
from reportweave.domain.finance.display import money_display
from reportweave.domain.requirements import TaskRequirements

if TYPE_CHECKING:
    from reportweave.agent.runtime.loop import RunResult


class AnswerVerifier(Protocol):
    """核验策略接口，允许应用层替换具体实现。"""

    def verify(self, task: TaskRequirements, answer: Answer, run: "RunResult",
               scope: ReportScope) -> VerificationResult:
        """对照任务要求、运行轨迹和授权范围，判断候选回答能否交付。"""
        ...


def _prepare_delivery(answer, task, materials, proofs, scope=None):
    """只在可独立复原的数值比较中替换不可靠正文，其他问题仍交由模型纠正。"""
    delivery = assemble(answer, task, materials, proofs=proofs)
    if (delivery.computation_records and not delivery.blocked and not materials
            and not answer.unavailable and not task.semantic_requirements
            and check_amounts(answer, delivery.calculations)):
        # 原文、限制与额外派生数全部丢弃。事实引用、可比性和最终评审仍须通过。
        delivery = assemble(answer, task, materials, proofs=proofs, facts_only=True)
    # 来源年度取自授权文档版本，不根据模型文字推断是否重述。
    years = {r.document_version_id: r.report_year for r in scope.reports} if scope else {}
    reqs = {r.id: r for r in task.facts}
    paired = set()
    for pair in task.comparisons:
        a, b = reqs[pair.left], reqs[pair.right]
        if ((a.stock_code, a.year, a.metric) == (b.stock_code, b.year, b.metric)
                and a.report_year and b.report_year and a.report_year != b.report_year):
            paired.update((a.id, b.id))
    notes = []
    for fact in delivery.facts:
        year = years.get(fact.citation.document_version_id)
        if year and fact.id in paired:
            column = "当期列" if year == fact.year else "比较列"
            source = f"{year}年报{column}"
            if f"{source}）为{fact.value:f}{fact.unit}" not in delivery.text:
                notes.append(f"{reqs[fact.id].stock_code} {fact.year}年{fact.basis}{fact.metric}"
                             f"（{source}）为{fact.value:f}{fact.unit}（PDF 第{fact.citation.pdf_page}页）。")
        elif year and year > fact.year and f"{year}年报比较列）" not in delivery.text:
            notes.append(f"{fact.year}年{fact.metric}取自{year}年年报（PDF 第{fact.citation.pdf_page}页）。")
    if notes:
        delivery = replace(delivery, text=delivery.text + "\n\n来源说明：" + "".join(dict.fromkeys(notes)))
    return delivery


class DefaultAnswerVerifier:
    """先执行可确定的规则检查，全部通过后再按需调用独立评审。"""

    def __init__(self, judge: ModelJudge | None = None, *, compose=None):
        """注入可选评审器，未提供时只执行程序核验。"""
        self.judge = judge
        self.compose = compose

    def verify(self, task: TaskRequirements, answer: Answer, run: "RunResult",
               scope: ReportScope, *, prepared=None) -> VerificationResult:
        """汇总本轮可修正的问题，交给 Loop 统一反馈。"""
        # 从实际工具回执建立依据，不能只信模型填入的引用。
        hits = collect_evidence(run, scope)
        disclosure = check_disclosures(task, answer, hits, scope)
        if disclosure.problem:
            return VerificationResult.problem("binding", disclosure.problem)
        if disclosure.citations:
            answer = answer.model_copy(update={"citations": tuple(dict.fromkeys(
                (*answer.citations, *disclosure.citations)))})
        errors = check_evidence(answer, hits, scope)
        errors.extend(check_text(task, answer, scope))
        if ("calculate" in task.operations and not task.comparisons
                and not (task.facts and answer.unavailable == {f.id for f in task.facts})):
            if not task.ambiguities or not any(mark in answer.text for mark in ("？", "?", "请明确", "请补充")):
                errors.append("未绑定计算公式与操作数，请说明缺项并请求澄清")
        if "directory" in task.operations and collect_directory(run, scope) is None:
            errors.append("缺少已授权目录证据，请调用 list_reports")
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
            if req.id in missing or req.kind == "text":
                continue
            # ID 只负责定位，仍需核对指标、财年、单位及来源年报所属公司。
            fact = facts.get(req.id)
            if (not fact or fact.metric != req.metric or fact.year != req.year
                    or (req.unit and fact.unit != req.unit)
                    or not matches_basis(task, req, fact.basis)
                    or not any(r.stock_code == req.stock_code and r.report_year >= req.year
                               and (req.report_year is None or r.report_year == req.report_year)
                               and r.document_version_id == fact.citation.document_version_id
                               for r in scope.reports)):
                errors.append(f"缺少 {req.id} {req.stock_code} {req.year} 年{req.metric}的匹配证据。"
                              f"按任务 ID 绑定 year={req.year}，单位={req.unit or '按原文'}，"
                              f"来源年报={req.report_year or '须包含该财年列'}，勿互换事实 ID。")
        # 集合差集得到仍需展示的事实。若缺项导致不足两个数据点，允许省略图表。
        required = {r.id for r in task.facts if r.kind == "numeric"} - missing
        insufficient = bool(missing) and len(required) < 2
        if "table" in task.deliverables and not required <= set(answer.table):
            errors.append("表格未覆盖要求的事实")
        if "chart" in task.deliverables and not insufficient and (not answer.chart or not required <= set(answer.chart.fact_ids)
                or (task.chart_type and answer.chart.kind != task.chart_type)):
            errors.append("图型或图表数据不满足要求")
        if not errors:
            try:
                # 试组装会重算差额或增长率，并检查图表配置；结果用于核对正文金额。
                proofs = comparative_rows(answer, task, hits, scope)
                preview = assemble(answer, task, materials, proofs=proofs)
                errors.extend(check_lineage(answer, preview, task, proofs))
                display = money_display(task)
                display_amounts = ()
                if (display and not errors and not missing and len(answer.facts) == 1
                        and not answer.text_facts and not materials):
                    # 先核对整条原始证据，再由程序生成唯一允许展示的换算数。
                    fact, = answer.facts
                    value = display.amount(fact)
                    display_amounts = (value,)
                    prefix = "约为" if display.places is not None else "为"
                    text = (f"{task.facts[0].stock_code} {fact.year}年{fact.basis or ''}{fact.metric}"
                            f"折合{prefix}{value}（PDF 第{fact.citation.pdf_page}页）。")
                    answer = answer.model_copy(update={"text": text, "limitations": ()})
                elif not errors and self.compose:
                    answer = generate(task, answer, preview, self.compose)
                    if task.claims:
                        answer = resolve_claims(task, answer)
                delivery = _prepare_delivery(answer, task, materials, proofs, scope)
                if unsupported_claim(delivery.text, task, answer):
                    errors.append("重述状态缺少对应科目和年度的直接依据，不能由比较列或差额推断")
                if unsupported_policy(delivery.text, task, answer):
                    errors.append("披露差额的政策原因缺少后报对应科目的附注引文，请补查或仅报告差额")
                if disclosure.notes:
                    delivery = replace(delivery, text=delivery.text + "\n\n" + "".join(disclosure.notes))
                if prepared is not None:
                    prepared.append(delivery)
                # 金额检查、语义评审和实际交付必须针对同一份正文。
                checked = answer.model_copy(update={"text": delivery.text, "limitations": ()})
                errors.extend(check_amounts(checked, delivery.calculations + display_amounts))
            except ValueError as exc:
                errors.append(str(exc))
        # 保序去重后一次反馈所有已发现的问题，规则不通过时跳过模型评审。
        if errors:
            return VerificationResult(status="repair", issues=tuple(
                VerificationIssue(code=issue_code(e), message=e) for e in dict.fromkeys(errors)))
        if self.judge:
            # 评审实际交付的程序计算与说明，避免要求模型另造派生事实。
            answer = checked
            # 封闭任务的语义评审只读引用过的证据，开放分析保留反证上下文。
            refs = (*answer.citations, *(f.citation for f in answer.facts), *(t.citation for t in answer.text_facts))
            cited = {(ref.document_version_id, ref.chunk_id) for ref in refs}
            selected = hits.values()
            if cited and task.operations and not task.operations & {"analyze"} and not answer.unavailable:
                selected = [hit for key, hit in hits.items() if key in cited]
            evidence = (*selected, *(m.source for m in materials))
            directory = collect_directory(run, scope)
            if directory is not None:
                return self.judge(task, answer, evidence, directory=directory)
            return self.judge(task, answer, evidence)
        return VerificationResult(status="pass")


class Review:
    """由 TurnExecutor 为每次运行创建，Loop 只依赖回调返回的决策。"""

    def __init__(self, task: TaskRequirements, scope: ReportScope, verifier: AnswerVerifier, *,
                 fast_path=True):
        """保存本次运行的任务与权限，供同一轮运行中的多次核验复用。"""
        self.fast_path = fast_path
        self.memory_context = None
        self.required_clarification = None
        self.financial = None
        self._disclosure_limit = None
        self.search_feedback = ""
        self.row_decisions = []
        self.state = TaskState()
        self.session = None
        self.reflection = None
        self.progress = ""
        self._fast_candidate = None
        self.task = task
        self.scope = scope
        self.verifier = verifier
        self.delivery: Delivery | None = None

    def sync_search(self, previous=None):
        """任务变化时同步检索与核验。旧工具结果仍可回读，旧决定不能自动继承。"""
        invalidated = set()
        if self.financial:
            invalidated = self.financial.replan(self.task)
            self.task = self.financial.task
        elif previous:
            # 基期本身不变时，取证来源仍可能随本期修订而变化。
            years = self.task.source_years
            invalidated = {key for key, year in previous.source_years.items() if years.get(key) != year}
        self.state.verified.difference_update(invalidated)
        if self.session:
            for key in invalidated:
                self.session.saved.pop(key, None)
        self._disclosure_limit = None
        self.search_feedback = ""
        self.progress = ""
        self._fast_candidate = None

    def quick_request(self, names):
        """通过与 Agent 相同的工具执行入口尝试单问。"""
        from reportweave.agent.workflows.quick import request
        if self.fast_path and type(self.verifier) is DefaultAnswerVerifier and refusal(self.task, self.scope):
            return "list_reports", {}
        return request(self.task, names) if self.fast_path else None

    def registered_answer(self, run, names, *, allow=True):
        """Agent 完成检索后尝试从当前证据闭合事实，仍经完整规则核验。"""
        if not (type(self.verifier) is DefaultAnswerVerifier and self.verifier.compose and self.task.facts):
            return None
        if allow and self.financial and self.financial.conflicts:
            return self.financial.clarification()
        if allow and self.task.structured and missing_version(self.task, self.scope):
            self._disclosure_limit = "当前范围无法唯一核实所需年报，无法按指定版本取数或计算差额。"
            return self._disclosure_limit
        from .registry import FactRegistry
        hits = collect_evidence(run, self.scope)
        registry = FactRegistry(self.scope, hits,
                                bindings=self.financial.matches if self.financial else None)
        parents = {key: c.parent for key, c in self.financial.concepts.items()
                   if key in self.financial.matches} if self.financial else {}
        answer = registry.candidate(self.task, parents=parents) if self.fast_path and allow else None
        if answer:
            problem = check_disclosures(self.task, answer, hits, self.scope).problem
            if unproved_parent(self.task, answer, hits, self.financial):
                problem = "未能核实指定父项下的金额，不能使用其他同名行或把空白计为零。"
            if problem:
                # 先允许补查附注。若再次请求自动交付仍缺证明，只交付固定限制。
                if self._disclosure_limit == problem:
                    return problem
                self._disclosure_limit = problem
                self.search_feedback = problem
                self.progress = problem
                return None
        if answer is None:
            import json
            rows = registry.resolve(self.task)
            missing = [r.id for r in self.task.facts if r.kind == "numeric" and r.id not in rows]
            progress = dict(selected_rows={k: f.citation.chunk_id for k, f in rows.items()},
                            unresolved=missing)
            self.progress = ("本轮可复用的授权行候选，未绑定项可继续检索或消歧。仍须满足原问的分析要求。"
                             + json.dumps(progress, ensure_ascii=False)) if rows or missing else ""
            return None
        self.state.route = "registry"
        self._fast_candidate = answer.model_dump_json()
        return self._fast_candidate

    def quick_answer(self, run):
        """以真实回执构造候选，未命中则安全回退。"""
        from reportweave.agent.workflows.quick import candidate
        listing = collect_directory(run, self.scope)
        answer = refusal(self.task, self.scope, listing)
        if answer is not None and listing is None:
            self.state.route = "fallback"
            return None
        if answer is None:
            answer = candidate(self.task, listing=listing, hits=collect_evidence(run, self.scope))
        self.state.route = "workflow" if answer else "fallback"
        self._fast_candidate = answer.model_dump_json() if answer else None
        return self._fast_candidate

    def __call__(self, run: "RunResult") -> VerificationResult:
        """以 review(candidate) 的形式接收 Loop 的候选结果，返回核验决策。"""
        self.state.stages.append("parse")
        result = self._evaluate(run)
        if self.reflection and result.status == "repair":
            self.reflection.failed(result)
        if hasattr(type(run), "tool_exchanges"):
            self.state.evidence.update(collect_evidence(run, self.scope))
            self.state.record(self.task, run, result, len(self.state.evidence))
        return result

    def _submission(self, run, text):
        from .submission import Submission
        session = self.session
        if self.reflection:
            from .reflection import ReflectiveSubmission
            patch = ReflectiveSubmission.model_validate_json(text)
            if patch.adjustment:
                self.reflection.note = patch.adjustment
        else:
            patch = Submission.model_validate_json(text)
        if patch.inconclusive:
            if (type(self.verifier) is not DefaultAnswerVerifier
                    or patch.model_dump(exclude_defaults=True, exclude={"inconclusive"})
                    or not session.can_abstain(self.task, run)):
                raise ValueError("仅在成功检索目标年报且没有可交付金额时，单独提交证据不足。")
            self.state.route = "inconclusive"
            self.delivery = Delivery("本轮检索的证据不足以核实所问金额，无法据此判断该项是否披露或金额是否为零。",
                                     (), (), None, ())
            return None
        if patch.additions:
            previous = {r.id: r for r in self.task.facts}
            for req in patch.additions:
                if req.source not in self.task.original_question or previous.get(req.id, req) != req:
                    raise ValueError("新增事实必须有原问依据，不能更改已有任务")
                previous[req.id] = req
            # New obligations never qualify for the automated fast path.
            self.task = TaskRequirements.model_validate({**self.task.model_dump(), "facts": tuple(previous.values()),
                                                         "answer_mode": "open", "memory_target": self.task.memory_target,
                                                         "memory_edit": self.task.memory_edit})
            self.fast_path = False
            self.sync_search()
        try:
            return session.expand(self.task, patch)
        finally:
            self.state.verified.intersection_update(session.saved)

    def _evaluate(self, run):
        """解析、校正可计算结论，随后统一核验、交付。"""
        # 兼容 Markdown 包裹的 JSON、裸 JSON 对象和普通文本。
        text = run.answer or ""
        if (self._disclosure_limit and text == self._disclosure_limit and not self.required_clarification
                and type(self.verifier) is DefaultAnswerVerifier):
            self.state.route = "disclosure_limit"
            self.delivery = Delivery(text, (), (), None, ())
            return VerificationResult(status="pass")
        if self.financial and self.financial.conflicts and not self.required_clarification:
            # 同名多行不能交由精排裁决。仅交付固定澄清，舍弃候选中的数值和引用。
            if type(self.verifier) is not DefaultAnswerVerifier:
                return VerificationResult.problem("binding", self.financial.clarification(), reject=True)
            self.state.route = "clarification"
            self.delivery = Delivery(self.financial.clarification(), (), (), None, ())
            return VerificationResult(status="pass")
        if text.startswith("```json") and text.endswith("```"):
            text = text[7:-3].strip()
        try:
            if self.required_clarification:
                # 缺失或同额时只核验系统生成的澄清，禁止用新增事实或自由正文绕过口径选择。
                answer = Answer(text=self.required_clarification)
            elif self.session and text != self._fast_candidate:
                try:
                    answer = self._submission(run, text)
                    if answer is None:
                        return VerificationResult(status="pass")
                except ValidationError:
                    raise
                except SearchUnavailable as exc:
                    return VerificationResult.problem("retrieval_error", str(exc))
                except ValueError as exc:
                    return VerificationResult.problem("invalid_answer", str(exc))
            elif text.startswith("{"):
                import json
                try:
                    data = json.loads(text)
                except ValueError:
                    data = None
                if isinstance(data, dict) and "selected_rows" in data:
                    from .registry import FactRegistry
                    if data.get("facts"):
                        return VerificationResult.problem("invalid_answer", "selected_rows 与 facts 只能选择一种。")
                    registry = FactRegistry(self.scope, collect_evidence(run, self.scope))
                    try:
                        data["facts"] = registry.selected(self.task, data.pop("selected_rows"))
                    except ValueError as exc:
                        return VerificationResult.problem("citation_error", str(exc))
                    text = json.dumps(data, ensure_ascii=False)
                # 兼容旧模型把文本实体放在数值数组的情况，只迁移已声明的文本 ID。
                ids = {r.id for r in self.task.facts if r.kind == "text"}
                if (ids and isinstance(data, dict) and isinstance(data.get("facts"), list)
                        and not data.get("text_facts") and all(isinstance(x, dict) for x in data["facts"])):
                    data["text_facts"] = [{k: v for k, v in x.items() if k not in ("unit", "metric", "year")}
                                          for x in data["facts"] if str(x.get("id")) in ids]
                    data["facts"] = [x for x in data["facts"] if str(x.get("id")) not in ids]
                    answer = Answer.model_validate(data)
                else:
                    answer = Answer.model_validate_json(text)
            else:
                answer = Answer(text=text)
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
        if self.financial and not self.financial.accepts(answer):
            return VerificationResult.problem("binding", "引用与指定报表、父项或已核验行不符，请按原问重新取证。")
        # 即使本次候选要补查，探索目标的修订记录也会延续到下一次核验。
        self.task = revise(self.task, answer.revisions)
        try:
            self.state.stages[-1] = "claim"
            if not (type(self.verifier) is DefaultAnswerVerifier and self.verifier.compose):
                answer = resolve_claims(self.task, answer)
        except ValueError as exc:
            return VerificationResult.problem("claim", str(exc))
        if hasattr(type(run), "tool_exchanges"):
            hits = collect_evidence(run, self.scope)
            if answer.facts and unproved_parent(self.task, answer, hits, self.financial):
                return VerificationResult.problem("binding", "尚未核实指定上级科目与原行的关系。")
            for fact in answer.facts:
                if any(req.id == fact.id and req.year == fact.year and req.metric == fact.metric
                       and (not req.unit or req.unit == fact.unit) and matches_basis(self.task, req, fact.basis)
                       and any(r.stock_code == req.stock_code and r.document_version_id == fact.citation.document_version_id
                               and (not req.report_year or req.report_year == r.report_year)
                               for r in self.scope.reports) for req in self.task.facts):
                    if not check_evidence(Answer(text="核对", facts=(fact,)), hits, self.scope):
                        self.state.verified.add(fact.id)
        verifier = self.verifier
        if self.session and self.session.mode == "render" and type(verifier) is DefaultAnswerVerifier:
            # Use the submitted analysis and deterministic fact lines. Keep the independent judge.
            verifier = DefaultAnswerVerifier(verifier.judge)
            if self.task.claims and run.answer != self._fast_candidate:
                try:
                    answer = resolve_claims(self.task, answer)
                except ValueError as exc:
                    return VerificationResult.problem("claim", str(exc))
        # 仅程序按完整授权目录或唯一原表行生成的候选可省略语义评审。
        if (self._fast_candidate and self._fast_candidate == run.answer and self.state.route in {"workflow", "registry"}
                and type(verifier) is DefaultAnswerVerifier):
            verifier = DefaultAnswerVerifier()
        self.state.stages[-1] = "rules"
        if type(verifier) is DefaultAnswerVerifier and verifier.judge:
            # 只为当前候选包装评审函数，不修改共享核验器。
            judge = verifier.judge

            def traced_judge(*args, **kwargs):
                """区分确定性拦截和独立语义评审。"""
                self.state.stages[-1] = "judge"
                return judge(*args, **kwargs)

            verifier = DefaultAnswerVerifier(traced_judge, compose=verifier.compose)
        prepared = []
        if type(verifier) is DefaultAnswerVerifier:
            decision = verifier.verify(self.task, answer, run, self.scope, prepared=prepared)
        else:
            decision = verifier.verify(self.task, answer, run, self.scope)
        # Loop 接收决策，TurnExecutor 只从通过核验的候选中取得交付内容。
        if decision.status == "pass":
            self.state.verified.update(f.id for f in (*answer.facts, *answer.text_facts))
            if prepared:
                self.delivery = prepared[0]
            else:
                materials = resolve_materials(self.task, answer, run, self.scope)
                proofs = comparative_rows(answer, self.task, collect_evidence(run, self.scope), self.scope)
                self.delivery = _prepare_delivery(answer, self.task, materials, proofs, self.scope)
            self.state.computations = self.delivery.computation_records
        return decision
