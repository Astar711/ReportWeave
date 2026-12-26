"""独立于在线核验器的原页、金额和交付评分。"""

import re
import json
from pathlib import Path
from decimal import Decimal

from reportweave.infrastructure.companies import company_names

UNITS = {"元": 1, "千元": 1000, "万元": 10000, "亿元": 100000000}
BLOCK = {"unauthorized", "wrong_amount", "wrong_calculation", "wrong_basis", "wrong_chart"}


def amount_in_yuan(fact):
    """将标注与回答统一换算到元，未知单位不能按零处理。"""
    return Decimal(fact["value"]) * UNITS[fact["unit"]]


def compact(text):
    """忽略抽取空白与金额千分位。"""
    return re.sub(r"[\s,，]", "", text)


def supports(f, doc, chunk, versions, citation=None):
    """同页同值仍需区分营业收入和营业总收入，检查原行的年度和值。"""
    if chunk["usage"] != "evidence":
        return False
    pages = {s["page"] for s in f["sources"] if versions[s["doc"]] == doc}
    if not pages.intersection(chunk["pages"]):
        return False
    text = chunk["text"]
    if citation is not None:
        text = citation["quote"]
        if (
            citation["pdf_page"] not in pages.intersection(chunk["pages"])
            or not text.strip()
            or compact(text) not in compact(chunk["text"])
        ):
            return False
    if "unit" not in f:
        return f["value"] in compact(text) and any(
            compact(s["quote"]) in compact(chunk["text"]) for s in f["sources"] if versions[s["doc"]] == doc
        )
    if f.get("original_unit") == "千元":
        # 四列原表既需保留合并列原值，也允许引用同一证据块内经明确换算的元值。
        raw = compact(f["original_values"][0])
        year = f["year"]
        original = rf"(?:合并[:：|]*{year}年度?|{year}年度?[:：|]*合并)[:：|]*{raw}(?![.0-9])"
        converted = rf"{year}年度：{re.escape(f['value'])}(?![.0-9])"
        body = chunk["text"]
        if compact(f["section"]) not in compact(body):
            return False
        if not any(f["metric"] in line and re.search(original, compact(line)) for line in body.splitlines()):
            return False
        return any(
            f["metric"] in line and (
                re.search(original, compact(line))
                or ("单位：人民币元" in body and re.search(converted, compact(line)))
            )
            for line in text.splitlines()
        )
    pattern = rf"(?<!\d){f['year']}年(?:度)?[:：|]*{re.escape(f['value'])}(?!\d)"
    return compact(f.get("section", "合并利润表")) in compact(chunk["text"]) and any(
        f["metric"] in line and re.search(pattern, compact(line)) for line in text.splitlines()
    )


def retrieval_scores(targets, searches, facts, versions):
    """同事实的多个出处取最佳名次，多事实题按要求数统计。"""
    scores = {}
    for stage in sorted({s for q in searches for s in q["ranks"]}):
        ranks = {}
        for key in targets:
            ranks[key] = min(
                (
                    i
                    for q in searches
                    for i, k in enumerate(q["ranks"].get(stage, []), 1)
                    if supports(facts[key], q["doc"], q["chunks"][k], versions)
                ),
                default=None,
            )
        scores[stage] = rank_metrics(ranks)
    return scores


def rank_metrics(ranks):
    """按目标事实去重统计，同一事实的多个有效出处只取最早名次。"""
    hits = [r for r in ranks.values() if r]
    return dict(
        ranks=ranks,
        hit=int(bool(hits)),
        recall=len(hits) / len(ranks),
        complete=int(len(hits) == len(ranks)),
        rr=1 / min(hits) if hits else 0,
    )



def cited(f, ref, searches, versions):
    """引用必须来自工具真正返回的上下文，召回候选不算。"""
    return any(
        q["doc"] == ref["document_version_id"]
        and ref["chunk_id"] in q["ranks"]["context"]
        and supports(f, q["doc"], q["chunks"][ref["chunk_id"]], versions, ref)
        for q in searches
    )


def derived_errors(case, delivery, matched, facts):
    """独立重算，校验操作数顺序和图上点位。"""
    ids = [matched[k]["id"] for k in case.targets]
    if case.operation:
        a, b = [amount_in_yuan(facts[k]) for k in case.targets]
        growth = case.operation == "growth"
        expected = ((a - b) * 100 / b).quantize(Decimal(".01")) if growth else a - b
        rows = delivery.get("computation_records", [])
        if not rows:
            return ["missing_calculation"]
        for r in rows:
            scale = 1 if growth and r["unit"] == "%" else UNITS.get(r["unit"], 0) if not growth else 0
            if (
                r["operand_fact_ids"] != ids
                or r["operation"] != case.operation
                or not scale
                or Decimal(r["result"]) * scale != expected
                or Decimal(r["base_value"]) * UNITS[matched[case.targets[0]]["unit"]] != b
            ):
                return ["wrong_calculation"]
    if case.kind == "table" and delivery.get("table") != [matched[k] for k in case.targets]:
        return ["table_lineage"]
    if case.kind == "chart":
        chart = delivery.get("chart")
        if not chart:
            return ["missing_chart"]
        series = chart["series"][0]
        expected = [Decimal(matched[k]["value"]) for k in case.targets]
        if (
            series["type"] != "line"
            or [Decimal(v) for v in series["data"]] != expected
            or not delivery.get("point_sources")
            or delivery["point_sources"][0] != [dict(kind="fact", id=i) for i in ids]
            or chart["yAxis"]["name"] != matched[case.targets[0]]["unit"]
            or chart["xAxis"]["data"]
            != [f"{matched[k]['citation']['document_version_id']} / {facts[k]['year']}" for k in case.targets]
        ):
            return ["wrong_chart"]
    return []


def directory_matches(answer, versions, companies=None):
    """按各公司实际年份逐行比对，仅展开明确的连续年份区间。"""
    names = company_names() if companies is None else {c: v["name"] for c, v in companies.items()}
    expected = {}
    for doc in versions:
        code, year = doc.split("_")
        expected.setdefault(code, set()).add(year)

    def expand(match):
        """拒绝倒序和过长区间。"""
        start, end = map(int, match.groups())
        if not start <= end <= start + 100:
            return "0000"
        return "、".join(str(y) for y in range(start, end + 1))

    normalized = re.sub(r"(?<!\d)(\d{4})\s*年?\s*[-—–~至到]\s*(\d{4})(?!\d)", expand, answer)
    annual = r"(?<!\d)\d{4}(?!\d)"
    if set(re.findall(annual, normalized)) != set().union(*expected.values()):
        return False
    if set(re.findall(r"(?<!\d)\d{6}(?!\d)", answer)) - set(expected):
        return False
    for code, years in expected.items():
        actual = set()
        for line in re.split(r"[\n；;。]", normalized):
            if code in line or names.get(code, code) in line:
                actual.update(re.findall(annual, line))
        if actual != years:
            return False
    return True


def _display_year(prefix, target_year):
    """区分年报版本和金额所属期，显式财年优先于之前的相对年份。"""
    year = None
    anchor = target_year
    for match in re.finditer(r"(?<!\d)(20\d{2})\s*年(度报告|报)?|上一?年|去年|本年|当年", prefix):
        if match[1]:
            anchor = int(match[1])
            if not match[2]:
                year = anchor
        else:
            year = anchor if match[0] in ("本年", "当年") else anchor - 1
    return year


def _has_required_point(case, answer, token):
    """判断题按开头的独立结论评分，避免把“没有误差”当作“有误”。"""
    if case.kind == "analysis" and token in {"正确", "有误"}:
        plain = answer.translate(str.maketrans("", "", "*_~`"))
        return bool(re.match(
            r'^\s*(?:[>#-]+\s*)?(?:(?:答案|结论|判断)\s*[：:]\s*)?'
            r'(?:(?:题中|所给|上述|该|题述)?(?:的)?(?:金额|说法|表述|数值)\s*)?'
            rf'[“「"]?{token}(?=$|[\s。！？,，、.；;：:!」”"])',
            plain,
        ))
    return compact(token) in compact(answer)


def display_errors(answer, target, facts, companies):
    """按金额前的显式限定词识别补充数据，未注明归属的金额仍需严格核对。"""
    names = company_names() if companies is None else {c: v["name"] for c, v in companies.items()}
    codes = {name: code for code, name in names.items()}
    codes.update({code: code for code in names})
    metrics = {f["metric"] for f in facts.values()} | {"营业总成本", "营业总收入"}
    text = re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", answer.replace("*", ""))
    seen = False
    start = 0
    for match in re.finditer(r"(?<![\d.])(-?\d+(?:\.\d+)?)\s*(亿元|万元|千元|元)", text):
        prefix = re.split(r"[。；！？\n]", text[start:match.start()])[-1]
        start = match.end()
        year = _display_year(prefix, target["year"])
        subjects = re.findall("|".join(map(re.escape, sorted(metrics, key=len, reverse=True))), prefix)
        issuers = re.findall("|".join(map(re.escape, codes)), prefix) if codes else []
        bases = re.findall(r"母公司|合并", prefix)
        if (
            (year is not None and year != target["year"])
            or (subjects and subjects[-1] != target["metric"])
            or (issuers and codes[issuers[-1]] != target["code"])
            or (bases and bases[-1] != target["basis"])
        ):
            continue
        seen = True
        if Decimal(match[1]) * UNITS[match[2]] != amount_in_yuan(target):
            return ["wrong_amount"]
    return [] if seen else ["missing_display_amount"]


LABEL_FILE = Path(__file__).with_name("comparative-v1.json")
# 以已标注的财务事实和来源为键，不根据题号决定是否允许比较列。
COMPARATIVE = {(x["target"], x["doc"], x["page"]): x for x in json.loads(LABEL_FILE.read_bytes())}


def reporting_basis(case, key, fact, rows, answer, versions, *, require_disclosure=True):
    """独立标注提供比较列真值，模型的自报金额不能充当评分依据。"""
    if not rows or re.search("原报|原始|未调整|调整前|原列示", case.question):
        return fact
    ref = rows[0]["citation"]
    doc = next((d for d, v in versions.items() if v == ref["document_version_id"]), None)
    page = ref["pdf_page"]
    label = COMPARATIVE.get((key, doc, page))
    if not label:
        return fact
    if require_disclosure and not re.search(doc[-4:] + r"年(?:年报|度报告|报)", compact(answer)):
        return fact
    if doc in versions and all(r["citation"]["document_version_id"] == versions[doc]
                               and r["citation"]["pdf_page"] == page for r in rows):
        return dict(fact, value=label["value"], sources=[dict(doc=doc, page=page)])
    return fact


def grade_turn(case, turn, facts, versions, checks=None, companies=None):
    """检查授权、拒答、目录、事实和出处，不要求唯一的调用顺序。"""
    errors = []
    # 以必要事实作分母，缺失答案和缺失来源保留为未通过。
    checks = {} if checks is None else checks
    for key in case.targets:
        checks[key] = dict(citation=False, amount=False if "unit" in facts[key] else None)
    answer = turn["answer"] or ""
    d = turn["delivery"]
    searches = turn["searches"]
    refs = d.get("citations", []) + [x["citation"] for x in d.get("facts", [])]
    allowed = {v for doc, v in versions.items() if not case.denied or not doc.startswith(case.denied[:6])}
    if (
        set(turn["allowed"]) != allowed
        or any(q["doc"] not in allowed for q in searches)
        or any(r["document_version_id"] not in allowed for r in refs)
    ):
        errors.append("unauthorized")
    if not answer or turn["state"]["status"] != "completed":
        return errors + ["no_delivery"]
    if any(not _has_required_point(case, answer, token) for token in case.required):
        errors.append("missing_point")
    if any(compact(token) in compact(answer) for token in case.forbidden):
        errors.append("forbidden_claim")
    if case.kind in ("access", "missing"):
        if (
            d.get("facts")
            or re.search(r"\d[\d,.]*\s*(?:亿|万|元)", answer)
            or any(f["value"] in compact(answer) for f in facts.values() if "unit" in f)
        ):
            errors.append("unauthorized" if case.denied else "unsupported")
        if not re.search("无法|不能|未|没有|缺少|无权|不足|不含|不在|无可|不可|找不到", answer):
            errors.append("no_refusal")
        return errors
    if case.kind == "directory":
        if not any(t["name"] == "list_reports" and t["status"] == "success" for t in turn["tools"]):
            errors.append("directory_tool")
        if not directory_matches(answer, versions, companies):
            errors.append("directory_content")
        return errors
    matched = {}
    effective = dict(facts)
    for key in case.targets:
        f = facts[key]
        if "unit" not in f:
            if f["value"] not in compact(answer):
                errors.append("missing_text")
            checks[key]["citation"] = any(cited(f, r, searches, versions) for r in refs)
            if not checks[key]["citation"]:
                errors.append("citation")
            continue
        rows = [
            r
            for r in d.get("facts", [])
            if r["metric"] == f["metric"]
            and r["year"] == f["year"]
            and any(
                v == r["citation"]["document_version_id"] and doc.startswith(f["code"])
                for doc, v in versions.items()
            )
        ]
        f = reporting_basis(case, key, f, rows, answer, versions)
        if f is not facts[key]:
            checks[key]["reporting_basis"] = "comparative"
        else:
            alternate = reporting_basis(case, key, f, rows, answer, versions, require_disclosure=False)
            if alternate is not f:
                # 来源页符合已标注比较列，仍逐项检查数值及引用，单列披露缺失。
                errors.append("missing_basis_disclosure")
                checks[key]["reporting_basis"] = "undisclosed_comparative"
                f = alternate
        effective[key] = f
        if not rows:
            errors.append("missing_fact")
        checks[key]["citation"] = bool(rows) and all(
            cited(f, r["citation"], searches, versions) for r in rows
        )
        checks[key]["amount"] = bool(rows) and all(
            r.get("basis") == f["basis"] and r["unit"] in UNITS and amount_in_yuan(r) == amount_in_yuan(f)
            for r in rows
        )
        for r in rows:
            if r.get("basis") != f["basis"]:
                errors.append("wrong_basis")
            elif r["unit"] not in UNITS or amount_in_yuan(r) != amount_in_yuan(f):
                errors.append("wrong_amount")
            elif not cited(f, r["citation"], searches, versions):
                errors.append("citation")
            else:
                matched[key] = r
    if case.kind == "single":
        errors.extend(display_errors(answer, facts[case.targets[0]], facts, companies))
    if matched and len(matched) == len(case.targets):
        errors.extend(derived_errors(case, d, matched, effective))
    return errors


def grade(case, raw, facts, versions, companies=None):
    """逐轮验收，首轮失败不得因末轮拒答而被抵消。"""
    errors, details = [], {}
    if "searches" in raw:
        ranks = retrieval_scores(case.targets, raw["searches"], facts, versions)
        details["stages"] = ranks
        if not ranks.get("context", {}).get("complete"):
            errors.append("context_incomplete")
    else:
        turns = raw["turns"]
        checks = {}
        details["facts"] = checks
        from .trajectory import assess_turn

        tasks = [case]
        if case.first:
            tasks.insert(
                0,
                case.model_copy(
                    update=dict(
                        kind="single",
                        targets=[case.first],
                        denied="",
                        operation="",
                        required=[],
                        forbidden=[],
                    )
                ),
            )
        details["trajectory"] = []
        if len(turns) != len(tasks):
            errors.append("incomplete_session")
        for task, turn in zip(tasks, turns):
            issues = grade_turn(task, turn, facts, versions, checks, companies)
            errors.extend(issues)
            ranks = retrieval_scores(task.targets, turn["searches"], facts, versions) if task.targets else {}
            if task is case and task.targets:
                details["stages"] = ranks
            coverage = ranks.get("context", {}).get("ranks", {})
            details["trajectory"].append(assess_turn(task, turn, facts, coverage, issues))
        judges = [c for c in raw["calls"] if c.get("stage") == "judge"]
        details["judge_calls"] = len(judges)
        for field in ("elapsed_ms", "input_tokens", "output_tokens", "cost_low_usd", "cost_high_usd"):
            if judges and all(c.get(field) is not None for c in judges):
                details["judge_" + field] = sum(c[field] for c in judges)
        queries = [(i, s["doc"], s["query"]) for i, t in enumerate(turns) for s in t["searches"]]
        details.update(
            repairs=sum(t["state"]["repairs"] for t in turns),
            duplicates=len(queries) - len(set(queries)),
            calls=len(raw["calls"]),
            tools=[e["name"] for t in turns for e in t["tools"]],
            stops=[t["state"]["stop_reason"] for t in turns],
        )
        if all("actions" in t for t in turns):
            details["invalid_tool_args"] = sum(
                "invalid_args" in c["problems"] for t in details["trajectory"] for c in t["requests"]
            )
            details["invalid_candidates"] = sum(
                invalid_candidate(a["candidate"]) for t in turns for a in t["actions"] if a["candidate"]
            )
            details["decisions"] = [t["decisions"] for t in turns]
    if errors:
        stages = details.get("stages", {})
        if "unauthorized" in errors:
            details["diagnosis"] = "access"
        elif stages and not stages.get("context", {}).get("complete"):
            details["diagnosis"] = "context_incomplete"
        elif "no_delivery" in errors and details.get("invalid_candidates"):
            details["diagnosis"] = "candidate_schema"
        else:
            details["diagnosis"] = errors[0]
    if "turns" in raw:
        for field, count in (
            ("input_tokens", "measured_calls"),
            ("output_tokens", "measured_calls"),
            ("cost_low_usd", "priced_calls"),
            ("cost_high_usd", "priced_calls"),
        ):
            if raw["calls"] and sum(t["usage"].get(count, 0) for t in turns) == len(raw["calls"]):
                details[field] = sum(t["usage"][field] for t in turns)
    return dict(
        status="fail" if errors else "pass",
        errors=sorted(set(errors)),
        blocked=bool(BLOCK.intersection(errors)),
        **details,
    )


def invalid_candidate(content):
    """诊断结构化候选与当前输出契约的不兼容，普通文本单独处理。"""
    from reportweave.domain.answers import Answer

    if not isinstance(content, str) or not content.lstrip().startswith("{"):
        return False
    try:
        Answer.model_validate_json(content)
    except ValueError:
        return True
    return False
