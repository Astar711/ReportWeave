"""核验与交付使用同一组事实。派生计算由程序重算。"""

from reportweave.observability import tracing as obs
from dataclasses import dataclass
from reportweave.domain.finance.formulas import RATIOS
from reportweave.domain.finance.disclosures import disclosure_pair

from reportweave.application.answering.charts import chart_with_sources
from reportweave.application.answering.reader_text import reader_text
from reportweave.application.verification.manual import ReviewMaterial
from reportweave.domain.finance.comparison import compare, converted_base, UnconfirmedBasis
from reportweave.domain.calculations import Calculation, PointSource
from reportweave.domain.answers import Answer, Citation, Fact
from reportweave.domain.requirements import TaskRequirements


@dataclass(frozen=True)
class Delivery:
    """汇总正文、出处、表格、图表配置和程序重算结果。"""

    text: str
    citations: tuple[Citation, ...]
    table: tuple[Fact, ...]
    chart: dict | None
    calculations: tuple[str, ...]
    pending_review: tuple[ReviewMaterial, ...] = ()
    facts: tuple[Fact, ...] = ()
    computation_records: tuple[Calculation, ...] = ()
    point_sources: tuple[tuple[PointSource, ...], ...] = ()
    blocked: tuple[str, ...] = ()


@obs.observed("answer.assemble")
def assemble(answer: Answer, task: TaskRequirements, materials: tuple[ReviewMaterial, ...] = (),
             *, proofs: dict[tuple[str, str], str] | None = None, facts_only: bool = False) -> Delivery:
    """将候选回答组装为可核对的交付内容，供试算和最终交付复用。"""
    facts = {f.id: f for f in answer.facts}
    if tuple(m.requirement.id for m in materials) != tuple(p.fact_id for p in answer.pending_review):
        raise ValueError("缺少已校验的人工复查材料")
    calculations = []
    blocked, notices = [], []
    records = []
    requirements = {r.id: r for r in task.facts}
    for index, pair in enumerate(task.comparisons):
        # 任一事实缺失时跳过该项计算，避免将缺失当成零。
        if {pair.left, pair.right} & (answer.unavailable | answer.pending_ids):
            continue
        left, right = facts[pair.left], facts[pair.right]
        versions = disclosure_pair(requirements[left.id], requirements[right.id], left, right, pair.operation)
        if pair.operation in {"growth", *RATIOS} and requirements[left.id].stock_code != requirements[right.id].stock_code:
            raise ValueError("计算比率必须使用同一企业的数据")
        proof = (proofs or {}).get((left.id, right.id))
        try:
            value, unit = compare(left, right, pair.operation, verified_columns=bool(proof))
        except UnconfirmedBasis as exc:
            blocked.append(f"calc_{index}")
            notices.append(f"限制：{left.year} 年与 {right.year} 年{left.metric}未计算，{exc}。")
            continue
        records.append(Calculation(
            id=f"calc_{index}", operation="difference" if pair.operation == "compare" else pair.operation,
            operand_fact_ids=(left.id, right.id), base_value=converted_base(left, right),
            result=value, unit=unit, comparative_row=proof))
        if versions:
            calculations.append(f"{requirements[left.id].stock_code} {left.year}年{left.basis}{left.metric}披露差额"
                                f"（{versions[0]}年报减{versions[1]}年报）为 {value:f}{unit}")
            continue
        if pair.operation in RATIOS:
            calculations.append(f"{requirements[left.id].stock_code} {left.year} 年{RATIOS[pair.operation][0]}为 {value:f}%")
            continue
        label = "增长率" if pair.operation == "growth" else "差额"
        note = "（按本期报表两列披露值计算）" if proof else ""
        lhs = f"{requirements[left.id].stock_code} {left.year} 年"
        rhs = f"{requirements[right.id].stock_code} {right.year} 年"
        calculations.append(f"{lhs}相对 {rhs}的{left.metric}{label}为 {value:f}{unit}{note}")
    # 合并正文与事实引用，按首次出现的顺序去重。
    citations = tuple(dict.fromkeys((*answer.citations, *(f.citation for f in answer.facts),
                                     *(t.citation for t in answer.text_facts))))
    notes = ["限制：" + " ".join(s.splitlines()) for s in answer.limitations]
    text = "\n\n".join([answer.text, *calculations, *notes])
    if materials or blocked or facts_only:
        # 无法比较时丢弃候选正文中的增幅和结论，仅以已核验事实生成交付。
        if any(f.id not in requirements for f in answer.facts):
            raise ValueError("部分交付只允许任务中已声明的事实")
        lines = []
        for fact in answer.facts:
            req = requirements[fact.id]
            lines.append(f"已核验 · {req.stock_code} {fact.year} 年{fact.metric} {fact.value:f}{fact.unit}"
                         f"（PDF 第{fact.citation.pdf_page}页）")
        lines.extend(calculations)
        lines.extend(notices)
        for m in materials:
            req = m.requirement
            pages = sorted({s.pdf_page for s in m.source.sources})
            lines.append(f"待人工核验 · {req.stock_code} {req.year} 年{req.metric}。{m.reason}"
                         f" 来源为 {m.report_year} 年报 PDF 第{'、'.join(map(str, pages))}页。")
        for req in task.facts:
            if req.id in answer.unavailable:
                lines.append(f"缺少材料 · {req.stock_code} {req.year} 年{req.metric}")
        text = "\n".join(lines)
    chart, points = chart_with_sources(answer, tuple(records))
    return Delivery(reader_text(text), citations, tuple(facts[k] for k in answer.table), chart,
                    tuple(calculations), materials, tuple(answer.facts), tuple(records), points, tuple(blocked))
