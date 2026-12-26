"""由应用生成受限的 ECharts 数据配置，禁止注入脚本和任意配置。"""

from reportweave.domain.answers import Answer
from reportweave.domain.calculations import Calculation, PointSource


def chart_option(answer: Answer) -> dict | None:
    """按模型选择的图型和事实顺序，组装单系列 ECharts 配置。"""
    spec = answer.chart
    if not spec:
        return None
    # 复用回答中的事实值，不接受模型单独填写图表数据。
    by_id = {fact.id: fact for fact in answer.facts}
    rows = [by_id[key] for key in spec.fact_ids]
    # 同一系列要求指标、单位、报表口径与重述标记一致。
    if len({(f.metric, f.unit, f.basis, f.restated) for f in rows}) != 1:
        raise ValueError("图表指标、单位或口径不一致")
    # 用文档版本和财年区分同年度的不同报告。
    labels = [f"{f.citation.document_version_id} / {f.year}" for f in rows]
    if len(set(labels)) != len(labels):
        raise ValueError("图表分类重复")
    # 返回配置字典，实际绘制由前端完成。
    return {"xAxis": {"type": "category", "data": labels},
            "yAxis": {"type": "value", "name": rows[0].unit},
            "series": [{"type": spec.kind, "name": rows[0].metric,
                        "data": [format(f.value, "f") for f in rows]}]}


def chart_with_sources(answer: Answer, records: tuple[Calculation, ...]):
    """原始序列与派生序列分别展示，避免金额与百分比共用坐标轴。"""
    chart = chart_option(answer)
    if not chart or not answer.chart:
        return None, ()
    ids = answer.chart.fact_ids
    sources = [tuple(PointSource(kind="fact", id=k) for k in ids)]
    labels = dict(zip(ids, chart["xAxis"]["data"], strict=True))
    # 仅展示两个操作数都在当前图中的比较，不混入其他企业或指标的计算。
    from reportweave.domain.finance.formulas import RATIOS
    for operation, title in (("growth", "增长率"), ("difference", "差额"),
                             *((key, spec[0]) for key, spec in RATIOS.items())):
        rows = [r for r in records if r.operation == operation and set(r.operand_fact_ids) <= labels.keys()]
        if not rows:
            continue
        chart["series"].append(dict(
            name=title, type="bar", unit=rows[0].unit,
            categories=[f"{labels[a]} 对比 {labels[b]}" for a, b in (r.operand_fact_ids for r in rows)],
            data=[format(r.result, "f") for r in rows]))
        sources.append(tuple(PointSource(kind="calculation", id=r.id) for r in rows))
    return chart, tuple(sources)
