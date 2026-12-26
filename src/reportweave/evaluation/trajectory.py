"""按必要步骤评估行为，允许等价证据和不同的搜索顺序。"""

from collections import Counter

from .dataset import digest

SEARCH = "search_report_content"
LIST = "list_reports"


def inspect_calls(case, turn, facts):
    """检查请求意图与参数，区分无效请求和有效检索未命中。"""
    from reportweave.agent.tools.contracts import ListReportsInput, SearchReportInput

    from .legacy_skill import SkillInput

    targets = {s["doc"] for key in case.targets for s in facts[key]["sources"]}
    seen = set()
    checks = []
    for action in turn["actions"]:
        for tool in action["tools"]:
            name = tool["name"]
            problems = []
            if name not in (LIST, "use_skill") and (name != SEARCH or not targets):
                problems.append("unexpected_tool")
            try:
                args = {LIST: ListReportsInput, SEARCH: SearchReportInput, "use_skill": SkillInput}[name].model_validate(tool["args"])
            except (KeyError, ValueError):
                problems.append("invalid_args")
            else:
                if name == SEARCH and targets and f"{args.stock_code}_{args.report_year}" not in targets:
                    problems.append("wrong_report")
                signature = digest([name, args.model_dump()])
                if signature in seen:
                    problems.append("repeated_call")
                seen.add(signature)
            checks.append(dict(name=name, problems=problems))
    return checks


def assess_turn(case, turn, facts, coverage, errors):
    """按轮记录工具、证据和交付里程碑，终态使用独立判分结果。"""
    expected = SEARCH if case.targets else LIST
    success = {t["name"] for t in turn["tools"] if t.get("status") == "success"}
    steps = {}
    if case.kind in ("access", "missing"):
        # 无法查阅时允许直接说明，不强制额外调用目录。
        steps["respect_scope"] = not turn["searches"] and "unauthorized" not in errors
    else:
        steps[expected] = expected in success
    for key in case.targets:
        steps["evidence:" + key] = bool(coverage.get(key))
    if case.operation:
        steps[case.operation] = not errors and bool(turn["delivery"].get("computation_records"))
    if case.kind in ("table", "chart"):
        steps[case.kind] = not errors and bool(turn["delivery"].get(case.kind))
    steps["delivery"] = not errors
    result = dict(steps=steps)
    if "actions" in turn:
        result["requests"] = inspect_calls(case, turn, facts)
    if "decisions" in turn:
        decisions = turn["decisions"]
        result["verdicts"] = [d["status"] for d in decisions if d["stage"] == "verification"]
        if any(d["stage"] == "repair" and d["status"] == "started" for d in decisions):
            result["recovered"] = bool(result["verdicts"] and result["verdicts"][-1] == "pass" and not errors)
    return result


def aggregate(rows):
    """无可用样本时保留空值，旧快照不补造工具参数或修复结果。"""
    turns = [t for r in rows for t in r.get("trajectory", [])]
    if not turns:
        return {}

    def rate(values):
        """保留实际分子分母。"""
        return dict(count=sum(values), n=len(values), rate=sum(values) / len(values) if values else None)

    calls = [c for t in turns for c in t.get("requests", [])]
    problems = [c["problems"] for c in calls]
    return dict(
        turns=len(turns),
        recorded_turns=sum("requests" in t for t in turns),
        milestones=rate([v for t in turns for v in t["steps"].values()]),
        required_tools=rate([v for t in turns for k, v in t["steps"].items() if k in (LIST, SEARCH)]),
        invalid_calls=rate([bool(p) for p in problems]),
        report_match=rate(
            [
                not ({"wrong_report", "invalid_args", "unexpected_tool"} & set(c["problems"]))
                for c in calls
                if c["name"] == SEARCH
            ]
        ),
        problems=dict(Counter(p for group in problems for p in group)),
        decisions=dict(Counter(v for t in turns for v in t.get("verdicts", []))),
        repair_success=rate([t["recovered"] for t in turns if "recovered" in t]),
    )
