"""披露口径的额外证据来自已授权回执。来源年份与调整说明分别核验。"""
import re
from dataclasses import dataclass
from datetime import date

from reportweave.domain.answers import Citation
from reportweave.domain.finance.disclosures import adjustment_match
from reportweave.domain.finance.ontology import ontology

LABELS = {"adjusted": "调整后", "restated": "重述后", "before": "调整或重述前"}


def missing_version(task, scope):
    """授权前置。可见原件缺失和同年度存在多个可见版本，都不选择其他年度替代。"""
    for req in task.facts:
        if req.disclosure and req.report_year is not None and sum(
                (r.stock_code, r.report_year) == (req.stock_code, req.report_year) for r in scope.reports) != 1:
            return True
    return False


@dataclass(frozen=True)
class DisclosureCheck:
    problem: str = ""
    notes: tuple[str, ...] = ()
    citations: tuple[Citation, ...] = ()


def supports_instant(req, hit):
    """年度行仅能独立证明年末余额。日期必须匹配同一证据行。"""
    return req.as_of is None or (
        req.as_of == date(req.year, 12, 31) and hit is not None and hit.row_evidence is not None
        and f"{req.year}年12月31日：" in hit.text)


def check_disclosures(task, answer, hits, scope):
    """声明重述需要同一授权版本的直接证据。支持单页、同句明示的调整金额。"""
    by_id = {f.id: f for f in answer.facts}
    sources = {r.document_version_id: r for r in scope.reports}
    notes, refs = [], []
    if answer.facts and missing_version(task, scope):
        return DisclosureCheck("当前范围无法唯一核实所需年报，无法按指定版本取数。")
    for req in task.facts:
        mode = req.disclosure
        fact = by_id.get(req.id)
        if not fact:
            continue
        if not supports_instant(req, hits.get((fact.citation.document_version_id, fact.citation.chunk_id))):
            return DisclosureCheck("当前年度行无法证明所问时点的余额，不能用其他日期的金额替代。")
        if not mode:
            continue
        doc = fact.citation.document_version_id
        report = sources.get(doc)
        if (not report or report.stock_code != req.stock_code or req.report_year not in (None, report.report_year)
                or len([r for r in scope.reports if (r.stock_code, r.report_year)
                        == (report.stock_code, report.report_year)]) != 1):
            return DisclosureCheck("无法唯一核对指定的年报版本。请明确来源年报。")
        if mode == "edition":
            return DisclosureCheck("缺少可核实的发布时间和更正记录，无法确认指定的发布版本。")
        if mode in ("annual", "comparative"):
            if (mode == "annual" and report.report_year != req.year
                    or mode == "comparative" and report.report_year <= req.year):
                return DisclosureCheck("原报当期列与后报比较列的来源不符，请核对年报及财年。")
            continue
        candidates = [h for (v, _), h in hits.items() if v == doc and h.document_version_id == doc
                      and h.usage == "evidence" and len({s.pdf_page for s in h.sources}) == 1
                      and not h.row_evidence and not h.table_title and len(h.text) <= 4096]
        if (not adjustment_match("\n".join(h.text for h in candidates), fact, mode)
                or ontology().parents(fact.metric)):
            return DisclosureCheck(f"当前证据无法确认{LABELS[mode]}金额。需要同一报告中明确列示该年度、口径、科目与金额的调整说明。")
        hit = next(h for h in candidates if adjustment_match(h.text, fact, mode))
        ref = Citation(document_version_id=doc, chunk_id=hit.chunk_id,
                       pdf_page=hit.sources[0].pdf_page, quote=hit.text)
        refs.append(ref)
        notes.append(f"{req.year}年{fact.basis}{fact.metric}的{LABELS[mode]}口径见"
                     f"{report.report_year}年报 PDF 第{ref.pdf_page}页。")
    return DisclosureCheck(notes=tuple(notes), citations=tuple(dict.fromkeys(refs)))


def unproved_parent(task, answer, hits, financial):
    """不能用同名的唯一非空行替代原问中指定的父项。"""
    for req in task.facts:
        names = ontology().requested_parents(req, task)
        if req.parent and names != {req.parent}:
            return True
        if names:
            fact = next((f for f in answer.facts if f.id == req.id), None)
            if not fact:
                continue
            if len(names) != 1:
                return True
            key = (fact.citation.document_version_id, fact.citation.chunk_id)
            hit = hits.get(key)
            if hit and hit.row_parent:
                label, source = hit.row_parent
                if label not in names or not source.bbox or source.pdf_page != fact.citation.pdf_page:
                    return True
                continue
            concept = financial.concepts.get(req.id) if financial else None
            if not concept or concept.parent not in names or financial.matches.get(req.id) != key:
                return True
    return False


def unsupported_claim(text, task, answer):
    """禁止把列位置、差值或生成模型的推断写成已证实的重述。"""
    if not answer.facts:
        return False
    affirmative = r"(?:已经|已|经追溯|确已|属于前期差错|进行了|发生了)(?:追溯)?重述|重述后(?:的)?(?:金额|数值|数据|为)"
    negative = r"(?:未发生|未|没有|无需)(?:追溯)?重述"
    if re.search(negative, text):
        return not all(f.restated is False for f in answer.facts)
    if re.search(affirmative, text):
        proven = {r.id for r in task.facts if r.disclosure == "restated"}
        return any(f.id not in proven and f.restated is not True for f in answer.facts)
    return False


def unsupported_policy(text, task, answer):
    """同一财年的披露差额可以直接计算，政策归因必须另引后报说明。"""
    if not any(marker in text for marker in ("追溯调整", "会计政策变更")):
        return False
    reqs = {r.id: r for r in task.facts}
    facts = {f.id: f for f in answer.facts}
    for pair in task.comparisons:
        a, b = reqs[pair.left], reqs[pair.right]
        if (not a.report_year or not b.report_year or a.report_year == b.report_year
                or (a.stock_code, a.year, a.metric) != (b.stock_code, b.year, b.metric)):
            continue
        later = facts.get(a.id if a.report_year > b.report_year else b.id)
        if not later or not any(
                ref.document_version_id == later.citation.document_version_id
                and ref.chunk_id != later.citation.chunk_id and later.metric in ref.quote
                and any(marker in ref.quote for marker in ("追溯调整", "会计政策变更"))
                for ref in answer.citations):
            return True
    return False
