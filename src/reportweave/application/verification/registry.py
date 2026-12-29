"""请求内的财务行索引。只引用实际返回的、已授权的证据，不持久化用户数据。"""

from dataclasses import dataclass

from reportweave.domain.answers import Answer, ChartSpec, Citation, Fact
from .evidence import check_evidence
from .tasks import matches_basis, resolve_claims


@dataclass(frozen=True)
class Entry:
    company: str
    report_year: int
    fact: Fact


class FactRegistry:
    def __init__(self, scope, hits, *, bindings=None):
        self.entries = {}
        self.bindings = bindings or {}
        self.parents = {}
        reports = {r.document_version_id: r for r in scope.reports}
        for hit in hits.values():
            row = hit.row_evidence
            report = reports.get(hit.document_version_id)
            if not row or not report or hit.usage != "evidence":
                continue
            for year in row.years:
                try:
                    if hit.currency not in (None, "人民币", "CNY") or hit.unit != "元":
                        continue
                    ref = Citation(document_version_id=hit.document_version_id, chunk_id=hit.chunk_id,
                                   pdf_page=row.source.pdf_page, quote=hit.text)
                    fact = Fact(id="row", year=year, value=row.amounts[row.years.index(year)], unit=hit.unit,
                                metric=row.metric, basis=row.scope, citation=ref)
                    if check_evidence(Answer(text="核对", facts=(fact,)), hits, scope):
                        continue
                except (ValueError, ArithmeticError):
                    continue
                self.entries[hit.chunk_id, year] = Entry(report.stock_code, report.report_year, fact)
                if hit.row_parent:
                    self.parents[hit.chunk_id] = hit.row_parent[0]

    def bind(self, req, report_year, basis, chunk=None):
        """必须唯一匹配企业、财年、来源报告、科目和报表口径。"""
        rows = [e.fact for (key, year), e in self.entries.items()
                if year == req.year and e.company == req.stock_code and e.report_year == report_year
                and req.report_year in (None, report_year) and e.fact.basis == basis
                and req.metric == e.fact.metric and req.unit in (None, e.fact.unit)
                and (chunk is None or key == chunk)]
        return rows[0].model_copy(update={"id": req.id}) if len(rows) == 1 else None

    def selected(self, task, selected):
        """模型只提交任务 ID 到行 ID 的映射，不接受模型自报的数值或页码。"""
        if not isinstance(selected, dict) or not selected or not all(isinstance(v, str) for v in selected.values()):
            raise ValueError("需要事实 ID 与证据行 ID 的映射")
        requirements = {r.id: r for r in task.facts if r.kind == "numeric"}
        if not selected.keys() <= requirements.keys():
            raise ValueError("未声明的事实 ID")
        facts = []
        for key, chunk in selected.items():
            req = requirements[key]
            entry = self.entries.get((chunk, req.year))
            if not entry:
                raise ValueError("目标年度或行 ID 无对应证据")
            fact = self.bind(req, entry.report_year, entry.fact.basis, chunk)
            if not fact or not matches_basis(task, req, fact.basis):
                raise ValueError("所选行与任务不一致")
            facts.append(fact.model_dump(mode="json"))
        return facts

    def resolve(self, task):
        """按事实槽位绑定证据。跨期操作数必须能由同一报表行证明。"""
        reqs = {r.id: r for r in task.facts if r.kind == "numeric"}
        sources = task.source_years
        shared = []
        for pair in task.comparisons:
            left, right = reqs[pair.left], reqs[pair.right]
            if left.year == right.year:
                continue
            if left.stock_code != right.stock_code or left.metric != right.metric:
                return {}
            current, prior = sorted((left, right), key=lambda f: -f.year)
            source = current.report_year or current.year
            if sources[prior.id] != source:
                return {}
            shared.append((current.id, prior.id))
        lookup = {}
        for key, req in reqs.items():
            if req.basis is None and "母公司" in task.original_question:
                continue
            target = self.bindings.get(key)
            fact = self.bind(req, sources[key], req.basis or "合并", target[1] if target else None)
            if target and fact and fact.citation.document_version_id != target[0]:
                continue
            if fact:
                lookup[key] = fact
        for left, right in shared:
            if left in lookup and right in lookup and lookup[left].citation != lookup[right].citation:
                lookup.pop(right)
        return lookup

    def candidate(self, task, names=None, *, parents=None):
        """只有提取器明确声明可结构化交付、证据齐全的任务才能免去语义评审。"""
        if not task.structured:
            return None
        lookup = self.resolve(task)
        if len(lookup) != len(task.facts):
            return None
        facts = tuple(lookup.values())
        ids = tuple(lookup)
        chart = None
        if "chart" in task.deliverables:
            if not task.chart_type or len(ids) < 2:
                return None
            chart = ChartSpec(kind=task.chart_type, fact_ids=ids)
        lines = []
        for req, fact in zip(task.facts, facts):
            parent = (parents or {}).get(req.id) or self.parents.get(fact.citation.chunk_id)
            label = f"{parent}项下的{fact.metric}" if parent else fact.metric
            source = ""
            if req.report_year and (req.disclosure or req.report_year != req.year or any(
                    other.id != req.id and (other.stock_code, other.year, other.metric) ==
                    (req.stock_code, req.year, req.metric) for other in task.facts)):
                column = "当期列" if req.report_year == req.year else "比较列"
                source = f"（{req.report_year}年报{column}）"
            lines.append(f"{req.stock_code} {req.year}年{fact.basis}{label}{source}为{fact.value:f}{fact.unit}"
                         f"（PDF 第{fact.citation.pdf_page}页）。")
        answer = Answer(text="\n".join(lines), facts=facts, table=ids if "table" in task.deliverables else (), chart=chart)
        if task.claims:
            try:
                resolved = resolve_claims(task, answer)
            except ValueError:
                return None
            return resolved if resolved is not answer else None
        return answer
