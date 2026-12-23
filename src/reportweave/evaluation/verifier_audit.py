"""用原页标注构造受控的工具回执和候选，不依赖生产核验器产生标准答案。"""

import json
import re
from decimal import Decimal
from time import perf_counter

from langchain_core.messages import AIMessage, ToolMessage

from reportweave.agent.runtime.loop import RunResult
from reportweave.agent.runtime.state import RunState
from reportweave.agent.tools.contracts import ReportSearchHit, SearchReportResult
from reportweave.application.verification.verifier import DefaultAnswerVerifier, Review
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.requirements import FactRequirement, TaskRequirements

from .dataset import ROOT, digest, load, write_lines
from .experiment import save


def probes(case, f, alternative=None):
    """固定任务、证据和权限，分别注入单处错误。坐标仅模拟行结构，不参与真值判定。"""
    source = f["sources"][0]
    doc, page = source["doc"], source["page"]
    year, metric = f["year"], f["metric"]
    amounts = re.findall(r"[\d,]+\.\d{2}", source["quote"])
    if f.get("original_unit") == "千元":
        # 受控核验探针使用换算到元的合并列，不混入母公司列。
        amounts = [str(int(x.replace(",", "")) * 1000) + ".00" for x in f["original_values"]]
    if f["unit"] != "元" or len(amounts) != 2 or amounts[0].replace(",", "") != f["value"]:
        raise ValueError(case.id)
    quote = f"{metric} | {year}年度：{amounts[0]} | {year - 1}年度：{amounts[1]}"
    location = dict(pdf_page=page, bbox=(0.0, 0.0, 1.0, 1.0))
    hit = ReportSearchHit(
        chunk_id="row",
        document_version_id=doc,
        text=quote,
        usage="evidence",
        table_title=f.get("section", "合并利润表"),
        unit="元",
        sources=[location],
        row_evidence=dict(
            parent_chunk_id="table",
            label=metric,
            years=[year, year - 1],
            amounts=amounts,
            scope=f["basis"],
            source=location,
        ),
    )
    args = dict(stock_code=f["code"], report_year=year, query=metric)
    messages = (
        AIMessage(content="", tool_calls=[dict(id="tool", name="search_report_content", args=args)]),
        ToolMessage(content=SearchReportResult(hits=[hit]).model_dump_json(), tool_call_id="tool"),
    )
    scope = ReportScope("audit", (ScopedReport(f["code"], year, doc),))
    req = FactRequirement(id="f1", stock_code=f["code"], year=year, metric=metric, source=case.question)
    task = TaskRequirements(original_question=case.question, facts=[req])
    ref = dict(document_version_id=doc, chunk_id="row", pdf_page=page, quote=quote)
    base = dict(
        id="f1", metric=metric, year=year, basis=f["basis"], unit="元", value=f["value"], citation=ref
    )
    changes = {
        "correct": {},
        "amount": {"value": str(Decimal(f["value"]) + Decimal(".01"))},
        "period": {"year": year - 1},
        "basis": {"basis": "母公司" if f["basis"] == "合并" else "合并"},
        "unit": {"unit": "万元"},
        "page": {"citation": dict(ref, pdf_page=page + 1)},
        "unseen": {"citation": dict(ref, chunk_id="not_returned")},
        "outside_scope": {"citation": dict(ref, document_version_id="unavailable")},
        "metric": {"metric": alternative or metric + "（错误科目）"},
        "schema": {"value": "非数值"},
    }
    for name, change in changes.items():
        fact = {**base, **change}
        answer = dict(
            text=f"{fact['year']}年{fact['basis']}{fact['metric']}为{fact['value']}{fact['unit']}。",
            facts=[fact],
        )
        run = RunResult(
            RunState(run_id=case.id, status="completed", stop_reason="候选"),
            messages,
            json.dumps(answer, ensure_ascii=False),
        )
        yield name, task, scope, run


def confusion(rows):
    """以应放行和应拦截分别作为分母。repair 和 reject 均阻止当前候选交付。"""
    result = {}
    for expected, key in ((True, "false_block"), (False, "false_accept")):
        group = [r for r in rows if r["should_pass"] == expected]
        errors = sum((r["actual"] == "pass") != expected for r in group)
        result[key] = dict(errors=errors, n=len(group), rate=errors / len(group) if group else None)
    return result


def audit(out, verifier=None, *, dataset=ROOT):
    """通过正式 Review 入口回放，默认不调用外部模型。"""
    manifest, facts, cases = load(dataset)
    engine = verifier or DefaultAnswerVerifier()
    rows = []
    for c in cases:
        if c.kind != "single":
            continue
        primary = facts[c.targets[0]]
        # 优先用同页真实科目制造混淆，尤其是金额相同但名称不同的行。
        neighbors = [
            other
            for other in facts.values()
            if "unit" in other
            and other["metric"] != primary["metric"]
            and other["sources"][0]["doc"] == primary["sources"][0]["doc"]
            and other["sources"][0]["page"] == primary["sources"][0]["page"]
        ]
        peer = max(
            neighbors, key=lambda item: (item["value"] == primary["value"], len(item["metric"])), default={}
        )
        for name, task, scope, run in probes(c, primary, peer.get("metric")):
            start = perf_counter()
            decision = Review(task, scope, engine)(run)
            rows.append(
                dict(
                    case=c.id,
                    variant=name,
                    should_pass=name == "correct",
                    actual=decision.status,
                    issues=[i.code for i in decision.issues],
                    ms=round((perf_counter() - start) * 1000, 3),
                )
            )
    if not rows:
        raise ValueError("核验器审计需要以元标注的双年度单事实题")
    summary = dict(
        **confusion(rows),
        n=len(rows),
        dataset=digest([manifest, facts]),
        rules_only=engine.judge is None,
        variants={
            name: confusion([r for r in rows if r["variant"] == name])
            for name in sorted({r["variant"] for r in rows})
        },
    )
    out.mkdir(parents=True, exist_ok=False)
    write_lines(out / "results.jsonl", rows)
    write_lines(out / "failures.jsonl", [r for r in rows if r["should_pass"] != (r["actual"] == "pass")])
    save(out / "metrics.json", summary)
    return summary
