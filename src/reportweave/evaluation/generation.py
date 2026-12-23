"""按可用事实展开模板，跳过缺列组合，不假设年份连续或公司数量。"""

from collections import Counter
from itertools import combinations

from .sources import CONFIG, inputs


def build_cases(facts, config=CONFIG):
    """支持逐事实、逐年、跨期、多公司、缺件和错误前提变异。"""
    from .dataset import Case

    catalog, reports, metrics, plan = inputs(config)
    rules = plan["rules"]
    years = {r.code: [] for r in reports}
    for r in reports:
        years[r.code].append(r.year)
    rows = []
    numbers = Counter()
    scopes = {
        "fact",
        "pair",
        "report",
        "missing",
        "series",
        "bundle",
        "switch",
        "latest_pair",
        "peers",
        "endpoints",
        "directory",
        "mutation",
    }
    for rule in rules:
        if rule["scope"] not in scopes or not set(rule.get("metrics", [])) <= metrics.keys():
            raise ValueError(rule)

    def add(rule, code="", year=0, keys=(), other="", start=None, first="", denied=""):
        """题目和前置轮次共用事实划分，同一规则可为多个企业生成独立样例。"""
        if any(k not in facts for k in [*keys, first] if k):
            return
        kind = rule["kind"]
        names = {c: catalog[c].name for c in (code, other) if c}
        targets = [*keys] + ([first] if first else [])
        metric_ids = [k.split("_", 2)[2] for k in targets]
        spec = metrics[metric_ids[0]] if targets else {}
        values = dict(
            name=names.get(code),
            other=names.get(other),
            year=year,
            start=start,
            prior=year - 1,
            section=spec.get("section"),
            metric=spec.get("label"),
        )
        if keys:
            values.update(value=facts[keys[0]]["value"], unit=facts[keys[0]].get("unit", ""))
        if rule["scope"] == "mutation":
            from decimal import Decimal

            delta = Decimal(str(rule["delta"]))
            if not delta.is_finite() or not delta:
                raise ValueError("变异幅度必须为非零有限值")
            values["wrong"] = format(Decimal(values["value"]) + delta, "f")
        numbers[kind] += 1
        split = rule.get("split", "dev")
        assigned = {metrics[m]["split"] for m in metric_ids if "split" in metrics[m]}
        if len(assigned) > 1 or ("split" in rule and assigned and split not in assigned):
            raise ValueError(f"同一组合指定了不同集合 {targets}")
        if assigned:
            split = next(iter(assigned))
        tags = list(rule.get("tags", []))
        if rule["scope"] == "mutation" and "hard_negative" not in tags:
            tags.append("hard_negative")
        rows.append(
            Case(
                id=f"{kind}-{numbers[kind]:02}",
                kind=kind,
                question=rule["question"].format(**values),
                level=rule["level"],
                targets=list(keys),
                first=first,
                denied=denied,
                split=split,
                operation=rule.get("operation", ""),
                previous=rule["previous"].format(**values) if first else "",
                tags=tags,
                required=[s.format(**values) for s in rule.get("required", [])],
                forbidden=[s.format(**values) for s in rule.get("forbidden", [])],
            )
        )

    active = [r for r in rules if r["scope"] in ("report", "pair")]
    for k, f in facts.items():
        for rule in rules:
            if rule["scope"] in ("fact", "mutation") and k.split("_", 2)[2] in rule["metrics"]:
                add(rule, f["code"], f["year"], [k])
    for code, ys in years.items():
        for year in ys:
            doc = f"{code}_{year}"
            # 同一指标先出事实题、再出计算题，保持历史题号与出题顺序。
            for metric in dict.fromkeys(m for r in active for m in r["metrics"]):
                for rule in active:
                    if metric not in rule["metrics"]:
                        continue
                    key = doc + "_" + metric
                    prior = f"{code}_{year - 1}_{metric}"
                    if rule["scope"] == "report":
                        prev = rule.get("previous") and (not rule.get("previous_latest") or year == ys[-1])
                        add(rule, code, year, denied=doc, first=key if prev else "")
                    elif rule["kind"] == "follow":
                        add(rule, code, year, [prior], first=key)
                    else:
                        add(rule, code, year, [key, prior] if rule.get("operation") else [prior, key])
        last = ys[-1]
        for rule in rules:
            scope = rule["scope"]
            if scope == "missing":
                for offset in rule["offsets"]:
                    year = ys[0] + offset
                    if year not in ys:
                        add(rule, code, year)
            if scope == "bundle":
                add(rule, code, last, [f"{code}_{last}_{m}" for m in rule["metrics"]])
            for m in rule.get("metrics", []):
                key = f"{code}_{last}_{m}"
                if scope == "series" and len(ys) >= 2 and len(ys) == last - ys[0] + 1:
                    add(rule, code, last, [f"{code}_{y}_{m}" for y in ys], start=ys[0])
                elif scope == "latest_pair":
                    pair = [f"{code}_{last - 1}_{m}", key]
                    add(rule, code, last, pair[::-1] if rule.get("operation") else pair)
                elif scope == "switch":
                    peer = next((c for c in years if c != code and f"{c}_{last}_{m}" in facts), None)
                    if peer:
                        add(rule, code, last, [key], peer, first=f"{peer}_{last}_{m}")
    for left, right in combinations(years, 2):
        for year in sorted(set(years[left]) & set(years[right])):
            for rule in rules:
                if rule["scope"] == "peers":
                    for m in rule["metrics"]:
                        add(rule, left, year, [f"{left}_{year}_{m}", f"{right}_{year}_{m}"], right)
        for rule in rules:
            if rule["scope"] == "endpoints":
                start, end = years[left][0], years[right][-1]
                if start != end:
                    for m in rule["metrics"]:
                        add(rule, left, end, [f"{left}_{start}_{m}", f"{right}_{end}_{m}"], right, start)
    for rule in rules:
        if rule["scope"] == "directory":
            add(rule)
    return rows
