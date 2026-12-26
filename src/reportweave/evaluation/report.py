"""以样本为配对单位，保留分母、不适用项和硬性失败。"""

import csv
import json
from collections import Counter
from math import ceil
from statistics import mean

from .dataset import digest, write_lines
from .experiment import save
from .trajectory import aggregate


def summarize(rows):
    """按题宏平均；任务失败、执行异常和评分异常分开统计。"""
    valid = [r for r in rows if r["status"] in ("pass", "fail")]
    counts = Counter(r["status"] for r in rows)
    times = sorted(r["seconds"] for r in valid)
    metrics = dict(
        total=len(rows),
        counts=dict(counts),
        scored=len(valid),
        pass_rate=counts["pass"] / len(valid) if valid else None,
        blocked=sum(r["blocked"] for r in valid),
        p95_seconds=times[ceil(0.95 * len(times)) - 1] if times else None,
        failures=dict(Counter(e for r in valid for e in r["errors"])),
        stages={},
    )
    for stage in sorted({s for r in valid for s in r.get("stages", {})}):
        items = [r["stages"][stage] for r in valid if stage in r.get("stages", {})]
        metrics["stages"][stage] = dict(
            n=len(items), **{m: mean(x[m] for x in items) for m in ("hit", "recall", "complete", "rr")}
        )
    for field in ("amount", "citation"):
        checks = [f[field] for r in valid for f in r.get("facts", {}).values() if f[field] is not None]
        if checks:
            metrics[field] = dict(n=len(checks), correct=sum(checks), rate=mean(checks))
    if trajectory := aggregate(valid):
        metrics["trajectory"] = trajectory
    for key in (
        "judge_calls",
        "judge_input_tokens",
        "judge_output_tokens",
        "judge_elapsed_ms",
        "judge_cost_low_usd",
        "judge_cost_high_usd",
        "calls",
        "repairs",
        "duplicates",
        "invalid_tool_args",
        "invalid_candidates",
        "input_tokens",
        "output_tokens",
        "cost_low_usd",
        "cost_high_usd",
    ):
        values = [r[key] for r in valid if key in r]
        if values:
            metrics[key] = dict(covered=len(values), total=sum(values), average=mean(values))
    return metrics


def write_report(out, rows, config):
    """生成逐题、分组、失败和便于阅读的实验摘要。"""
    from pathlib import Path

    summary = summarize(rows)
    summary["grader"] = digest(
        [
            Path(__file__).with_name(p + ".py").read_text(encoding="utf8")
            for p in ("grading", "report", "trajectory")
        ] + [Path(__file__).with_name("comparative-v1.json").read_text(encoding="utf8")]
    )
    summary["groups"] = {
        k: {str(v): summarize([r for r in rows if r[k] == v]) for v in sorted({r[k] for r in rows})}
        for k in ("kind", "level", "split", "reviewed")
    }
    summary["groups"]["tags"] = {
        tag: summarize([r for r in rows if tag in r.get("tags", [])])
        for tag in sorted({t for r in rows for t in r.get("tags", [])})
    }
    save(out / "metrics.json", summary)
    write_lines(out / "results.jsonl", rows)
    bad = [r for r in rows if r["status"] != "pass"]
    write_lines(out / "failures.jsonl", bad)
    with (out / "cases.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames="id kind level split reviewed status errors blocked seconds".split(),
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)
    lines = [
        "# 年报问答实验",
        "",
        f"模式 {config['mode']}，索引 {config['index']}，模型 {config['model']}。",
        f"共 {len(rows)} 题，已评分 {summary['scored']}，通过 {summary['counts'].get('pass', 0)}，"
        f"阻断 {summary['blocked']}，待人工审核 {sum(not r['reviewed'] for r in rows)}。",
        f"每份报告 K={config['k']}。" if config["mode"] == "search" else "按末轮实际工具范围统计。",
        "",
        "|阶段|题数|命中率|事实召回|完整率|MRR|",
        "|---|---|---|---|---|---|",
    ]
    for stage, v in summary["stages"].items():
        lines.append(f"|{stage}|{v['n']}|{v['hit']:.2%}|{v['recall']:.2%}|{v['complete']:.2%}|{v['rr']:.3f}|")
    for field, label in (("amount", "结构化金额及口径"), ("citation", "必要事实引用")):
        if field in summary:
            item = summary[field]
            lines.extend(["", f"{label}通过 {item['correct']}/{item['n']}。"])
    if t := summary.get("trajectory"):
        lines.extend(
            [
                "",
                "## Agent 行为与核验",
                "",
                f"共 {t['turns']} 轮，含工具参数记录 {t['recorded_turns']} 轮。",
                "",
            ]
        )
        for key, label in (
            ("required_tools", "必要工具成功调用"),
            ("report_match", "检索目标匹配"),
            ("invalid_calls", "无效调用"),
            ("milestones", "里程碑完成"),
            ("repair_success", "修复后交付且独立评分通过"),
        ):
            item = t[key]
            lines.append(f"- {label} {item['count']}/{item['n']}" if item["n"] else f"- {label} 暂无样本")
        lines.append(f"- 语义评审请求 {summary['judge_calls']['total']} 次")
    lines.extend(["", "## 按场景统计", ""])
    for name, v in summary["groups"]["kind"].items():
        lines.append(
            f"- {name} 通过 {v['counts'].get('pass', 0)} / 已评分 {v['scored']}，应跑 {v['total']}。"
        )
    lines.extend(["", "## 需排查", ""])
    for r in bad:
        lines.append(
            f"- {r['id']} {r['status']} {r.get('error') or ', '.join(r.get('errors', []))} {r.get('diagnosis', '')}"
        )
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf8")
    return summary


def compare(before, after):
    """严格对齐题库、评分器、运行模式与案例，禁止静默丢弃异常。"""

    def read(path):
        """只接纳完整可比实验。"""
        cfg = json.loads((path / "manifest.json").read_bytes())
        rows = [json.loads(s) for s in (path / "results.jsonl").read_text(encoding="utf8").splitlines()]
        data = {r["id"]: r for r in rows}
        if (
            len(rows) != len(data)
            or set(data) != set(cfg["cases"])
            or any(r["status"] not in ("pass", "fail") for r in rows)
        ):
            raise ValueError("存在未完成或无效样例")
        return (
            cfg["dataset"],
            cfg["mode"],
            cfg["k"],
            json.loads((path / "metrics.json").read_bytes())["grader"],
        ), data

    a, old = read(before)
    b, new = read(after)
    if a != b or old.keys() != new.keys():
        raise ValueError("实验口径不同")
    deltas = {}
    for metric in ("input_tokens", "output_tokens", "cost_low_usd", "cost_high_usd"):
        paired = [new[k][metric] - old[k][metric] for k in old if metric in new[k] and metric in old[k]]
        if paired:
            deltas[metric] = dict(n=len(paired), mean_delta=mean(paired))
    return dict(
        n=len(old),
        usage_delta=deltas,
        pass_rate_delta=mean(int(new[k]["status"] == "pass") - int(old[k]["status"] == "pass") for k in old),
        regressions=[k for k in old if old[k]["status"] == "pass" and new[k]["status"] == "fail"],
        improvements=[k for k in old if old[k]["status"] == "fail" and new[k]["status"] == "pass"],
        blocked=[k for k in new if new[k]["blocked"]],
        mean_seconds_delta=mean(new[k]["seconds"] - old[k]["seconds"] for k in old),
    )
