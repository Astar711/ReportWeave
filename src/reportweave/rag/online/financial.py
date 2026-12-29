"""单次问答的财务检索计划。权限和需求来自服务端，模型不指定 SQL 或事实值。"""
from decimal import Decimal

from reportweave.domain.finance.ontology import ontology
from reportweave.domain.report_scope import ReportScope
from reportweave.domain.requirements import TaskRequirements


class FinancialSession:
    def __init__(self, mode: str, scope: ReportScope, task: TaskRequirements):
        if mode not in ("facts", "ontology"):
            raise ValueError("未知财务检索模式")
        self.mode, self.scope = mode, scope
        self.concepts = {}
        self.conflicts = set()
        self.matches = {}
        self.returned = set()
        self.trace = []
        self.task = None
        self.years = {}
        self.replan(task)

    def replan(self, task: TaskRequirements) -> set[str]:
        """保留每轮对象的引用，修订后使受影响的旧目标与索引命中失效。"""
        previous = {r.id: r for r in self.task.facts} if self.task else {}
        old_concepts, old_years = self.concepts, self.years
        self.concepts = {}
        self.conflicts.clear()
        self.hints = {}
        facts = []
        for req in task.facts:
            if self.mode == "ontology" and req.kind == "numeric":
                catalog = ontology()
                choices = catalog.candidates(req.metric)
                if not choices:
                    suggestions = catalog.suggest(req.metric, req.basis)
                    if suggestions:
                        self.hints[req.id] = suggestions
                if req.metric in catalog.ambiguous:
                    self.conflicts.add(req.id)
                elif choices:
                    # 同名父项须有原问中的明确限定。多个任务只看各自的原问片段。
                    context = task.original_question if len(task.facts) == 1 else req.source
                    if len(choices) > 1 or req.parent:
                        parents = catalog.requested_parents(req, task)
                        choices = [c for c in choices if c.parent in parents]
                        if len(parents) > 1 or (req.parent and parents != {req.parent}):
                            self.conflicts.add(req.id)
                    if len(choices) == 1:
                        c = choices[0]
                        if c.basis and (req.basis not in (None, c.basis)
                                        or "母公司口径" in context and c.basis == "合并"):
                            self.conflicts.add(req.id)
                        else:
                            self.concepts[req.id] = c
                            req = req.model_copy(update={"metric": c.label, "basis": req.basis or c.basis})
                    # 无限定时仍可按原指标查唯一行，重复时由索引拒绝自动选择。
            facts.append(req)
        self.task = task.model_copy(update={"facts": tuple(facts)})
        by_id = {r.id: r for r in facts}
        self.years = self.task.source_years
        for pair in self.task.comparisons:
            left = self.concepts.get(pair.left)
            right = self.concepts.get(pair.right)
            if (left and right and left.label == right.label and left.id != right.id
                    and by_id[pair.left].report_year != by_id[pair.right].report_year):
                self.conflicts.update((pair.left, pair.right))
        changed = {key for key in previous.keys() | by_id.keys()
                   if previous.get(key) != by_id.get(key) or old_years.get(key) != self.years.get(key)
                   or old_concepts.get(key) != self.concepts.get(key)}
        invalidated = changed | self.conflicts
        for key in self.matches.keys() & invalidated:
            self.returned.discard(self.matches.pop(key))
        if previous:
            self.trace.append(dict(event="replan", changed=sorted(changed)))
        return invalidated

    def _eligible(self, version):
        task = self.task
        if task.ambiguities:
            return
        years = self.years
        for req in task.facts:
            if req.kind != "numeric" or req.unit not in (None, "元") or req.id in self.conflicts:
                continue
            if req.basis is None and "母公司" in task.original_question:
                continue
            if self.scope.resolve(req.stock_code, years[req.id]) == version:
                yield req, years[req.id]

    def combine(self, store, document, version, base, limit, fits):
        """独立查行。命中回读同一发布的原块，共用 Top K 与工具回执预算。"""
        if not any(r.document_version_id == version for r in self.scope.reports):
            raise PermissionError("报告不在本轮允许的范围内")
        targets, excluded = {}, set()
        for req, report_year in self._eligible(version):
            concept = self.concepts.get(req.id)
            basis = req.basis or "合并"
            results = store.lookup(document=version, fiscal_year=req.year, basis=basis, metric=req.metric,
                                   concept=concept.id if concept else None)
            self.trace.append(dict(id=req.id, concept=concept.id if concept else None, count=len(results)))
            if len(results) > 1:
                self.conflicts.add(req.id)
                continue
            if not results:
                continue
            item, = results
            chunk = document.get(item.chunk)
            row = chunk.row_evidence
            if (item.document != version or item.stock != req.stock_code or item.report_year != report_year
                    or item.fiscal_year != req.year or item.basis != basis or item.metric != req.metric
                    or concept and (item.concept != concept.id or item.statement != concept.statement
                                    or item.parent != concept.parent)
                    or chunk.document_version_id != version
                    or not row or chunk.usage != "evidence" or row.metric != req.metric or row.scope != basis
                    or row.source != item.source or row.parent_chunk_id != item.parent_chunk
                    or row.label != item.label or item.context != chunk.table.context_sources
                    or item.amount != Decimal(row.amounts[row.years.index(req.year)].replace(",", ""))):
                raise ValueError("财务索引与授权原行不一致")
            self.matches[req.id] = (version, chunk.chunk_id)
            targets[chunk.chunk_id] = chunk
            # 有明确父项时，禁止混合检索中的同名兄弟行挤入自动绑定。
            if concept and concept.parent:
                excluded.update(c.chunk_id for c in base if c.row_evidence and c.row_evidence.metric == req.metric
                                and c.row_evidence.scope == basis and c.chunk_id != item.chunk)
        # 同一轮补查时先填仍欠缺的原行，给正文和其他证据留出位置。
        new = [c for key, c in targets.items() if (version, key) not in self.returned]
        chosen = {}
        for c in (*new, *base, *targets.values()):
            if len(chosen) >= limit:
                break
            if c.chunk_id in excluded and c.chunk_id not in targets:
                continue
            if c.chunk_id not in chosen and fits([*chosen.values(), c]):
                chosen[c.chunk_id] = c
        self.returned.update((version, key) for key in chosen if key in targets)
        return tuple(chosen.values())

    def clarification(self):
        for f in self.task.facts:
            if f.id in self.conflicts:
                parents = sorted(ontology().parents(f.metric))
                if parents:
                    return f"请明确{f.metric}所属的上级科目，可选{'、'.join(parents)}。"
        return "请明确需要的报表口径和上级科目，以便区分同名或含义不明确的指标。"

    def accepts(self, answer):
        """提交与自动交付共用约束，不能改用另一报告、另一父项的同值原行。"""
        for f in answer.facts:
            if f.id in self.matches and self.matches[f.id] != (f.citation.document_version_id, f.citation.chunk_id):
                return False
            concept = self.concepts.get(f.id)
            if concept and concept.parent and f.id not in self.matches:
                return False
        return True
