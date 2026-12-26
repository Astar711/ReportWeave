"""仅信任本次授权检索返回的证据。支持可直接核对的原文数值，复杂表格不猜测。"""

from reportweave.observability import tracing as obs
import re
from decimal import Decimal
from typing import TYPE_CHECKING

from pydantic import ValidationError

from reportweave.agent.tools.contracts import ListReportsResult, ReportSearchHit, DeliverySearchInput, SearchReportResult
from reportweave.domain.report_scope import ReportScope
from reportweave.domain.finance.comparison import SCALES
from reportweave.domain.answers import Answer, Fact
from reportweave.domain.requirements import TaskRequirements

# Loop 也会导入本模块。只在静态类型检查时导入 RunResult，避免运行时循环导入。
if TYPE_CHECKING:
    from reportweave.agent.runtime.loop import RunResult
    from reportweave.application.answering.assembler import Delivery


def collect_directory(run: "RunResult", scope: ReportScope) -> ListReportsResult | None:
    """只采纳本轮成功返回且与授权范围一致的完整目录，区分空目录与未查询。"""
    allowed = {(r.stock_code, r.report_year) for r in scope.reports}
    for call, message in run.tool_exchanges():
        if call["name"] != "list_reports" or message.status != "success" or not isinstance(message.content, str):
            continue
        try:
            directory = ListReportsResult.model_validate_json(message.content)
        except ValidationError:
            continue
        # 目录工具返回全量清单。拒绝越权、遗漏或重复的条目，不把部分清单当作完整目录。
        pairs = [(c.stock_code, year) for c in directory.companies for year in c.report_years]
        if len(pairs) == len(allowed) and set(pairs) == allowed:
            return directory
    return None


def collect_evidence(run: "RunResult", scope: ReportScope) -> dict[tuple[str, str], ReportSearchHit]:
    """从本次完整工具轨迹收集可直接作证的命中，按版本和块 ID 建索引。"""
    allowed = {r.document_version_id for r in scope.reports}
    hits = {}
    for call, message in run.tool_exchanges():
        if call["name"] != "search_report_content" or message.status != "success":
            continue
        try:
            batch = SearchReportResult.model_validate_json(message.content)
        except ValidationError:
            continue  # 工具错误不提供证据
        for hit in batch.hits:
            if hit.document_version_id in allowed and hit.usage == "evidence":
                # 相同标识可以重复命中，但内容冲突时不能静默覆盖。
                key = (hit.document_version_id, hit.chunk_id)
                if key in hits and hits[key] != hit:
                    raise ValueError("相同证据标识的原文冲突")
                hits[key] = hit
    return hits


def unavailable_ids(task: TaskRequirements, run: "RunResult", scope: ReportScope) -> set[str]:
    """仅以当前范围或实际零命中证明缺口，不将普通工具故障或主动省略视为零。"""
    # empty 按事实 ID 记录零命中，found 按公司和报告年度记录任意命中。
    empty, found = set(), set()
    for call, message in run.tool_exchanges():
        if call["name"] != "search_report_content" or message.status != "success":
            continue
        try:
            request = DeliverySearchInput.model_validate(call["args"])
            result = SearchReportResult.model_validate_json(message.content)
        except ValidationError:
            continue
        key = (request.stock_code, request.report_year)
        if result.hits:
            found.add(key)
        else:
            for req in task.facts:
                # 查询词需包含指标原名，避免用无关查询的空结果证明该指标缺失。
                if (req.stock_code, req.report_year or req.year) == key and req.metric in request.query:
                    empty.add(req.id)
    visible = {(r.stock_code, r.report_year) for r in scope.reports}
    # 范围外可标缺失。范围内若同一公司同一报告年有过命中，就不单凭空结果放行。
    return {req.id for req in task.facts if (req.stock_code, req.report_year or req.year) not in visible
            or (req.id in empty and (req.stock_code, req.report_year or req.year) not in found)}


def _supports(fact: Fact) -> bool:
    """检查引文是否直接写明指标、数值和单位，并核对已声明的财务口径。"""
    # 去除数字中的千位分隔符，再按“指标 + 数值 + 单位”匹配。
    quote = re.sub(r"(?<=\d)[,，](?=\d{3}(?:\D|$))", "", fact.citation.quote)
    # 将指标和单位按普通文本处理，避免括号等字符改变正则含义。
    pattern = re.escape(fact.metric) + r"\s*(?:发生额)?\s*(?:为|是|[:：])?\s*(?:人民币)?\s*([-+]?\d+(?:\.\d+)?)\s*" + re.escape(fact.unit)
    match = re.search(pattern, quote)
    if not match or Decimal(match[1]) != fact.value:
        return False
    if fact.basis and (fact.basis not in quote or ("母公司" in quote and "合并" in quote)):
        return False
    if fact.restated is not None and ("已重述" if fact.restated else "未重述") not in quote:
        return False
    # 出现多个年份时无法仅凭这个模式判断数值归属，保守拒绝。
    periods = set(re.findall(r"(?<!\d)((?:19|20)\d{2})\s*年", quote))
    return not periods or periods == {str(fact.year)}


def _supports_row(fact: Fact, hit: ReportSearchHit) -> bool:
    """只使用工具回执中的已核验行，不允许从另一个年度、科目或报表借用数字。"""
    row = hit.row_evidence
    if not row or fact.year not in row.years or fact.restated is not None:
        return False
    if (hit.usage != "evidence" or hit.sources != (row.source,) or not row.source.bbox
            or row.source.pdf_page != fact.citation.pdf_page or not hit.table_title
            or row.scope not in hit.table_title or fact.basis != row.scope or fact.unit != hit.unit
            or fact.unit != "元"):
        return False
    # 仅移除报表行号与列举前缀，禁止用子串将“营业总收入”认作“营业收入”。
    label = re.sub(r"^(?:[一二三四五六七八九十]+、|(?:其中|加|减)[:：])", "", row.label).strip()
    if fact.metric not in (label, row.label):
        return False
    amount = row.amounts[row.years.index(fact.year)]
    quote = fact.citation.quote
    return (row.label in quote and Decimal(amount.replace(",", "")) == fact.value
            and re.search(rf"{fact.year}年(?:度|12月31日)：{re.escape(amount)}(?![0-9.,])", quote) is not None)


def comparative_rows(answer: Answer, task: TaskRequirements, hits: dict, scope: ReportScope) -> dict:
    """只采用本轮已授权、本期事实实际引用的核验行，核对上年列与独立基期值。"""
    facts = {f.id: f for f in answer.facts}
    reports = {r.document_version_id: r for r in scope.reports}
    proofs = {}
    for pair in task.comparisons:
        if pair.left not in facts or pair.right not in facts:
            continue
        current, prior = sorted((facts[pair.left], facts[pair.right]), key=lambda f: -f.year)
        if current.year == prior.year or current.restated is not None or prior.restated is not None:
            continue
        ref = current.citation
        report = reports.get(ref.document_version_id)
        base = reports.get(prior.citation.document_version_id)
        hit = hits.get((ref.document_version_id, ref.chunk_id))
        if (not report or not base or report.stock_code != base.stock_code or report.report_year != current.year
                or current.metric != prior.metric or current.basis != prior.basis or prior.unit != current.unit
                or not hit or not _supports_row(current, hit)):
            continue
        row = hit.row_evidence
        if prior.year not in row.years:
            continue
        # 以结构化年度列核对金额，不能仅凭两份报告都没有重述标记就放行。
        amount = Decimal(row.amounts[row.years.index(prior.year)].replace(",", ""))
        if amount == prior.value:
            proofs[pair.left, pair.right] = hit.text.splitlines()[-1]
    return proofs


@obs.observed("verification.check_evidence", count=True)
def check_evidence(answer: Answer, hits: dict, scope: ReportScope) -> list[str]:
    """返回核验发现的问题列表，先查引用出处，再查每个财务事实。"""
    errors = []
    years = {r.document_version_id: r.report_year for r in scope.reports}
    # 正文引用和事实引用都要查。跨页块只能确认页码属于该块。
    for ref in (*answer.citations, *(f.citation for f in answer.facts), *(t.citation for t in answer.text_facts)):
        hit = hits.get((ref.document_version_id, ref.chunk_id))
        if (not hit or hit.usage != "evidence" or ref.document_version_id not in years or ref.quote not in hit.text
                or ref.pdf_page not in {s.pdf_page for s in hit.sources}):
            errors.append("引用的版本、块、页码或引文未通过验证")
    for fact in answer.facts:
        hit = hits.get((fact.citation.document_version_id, fact.citation.chunk_id))
        report_year = years.get(fact.citation.document_version_id)
        # 年报中可以披露前期比较数，跨年度取数需要引文显式标明所属期。
        period_ok = report_year == fact.year or (
            report_year is not None and fact.year < report_year and f"{fact.year}年" in fact.citation.quote
        )
        supported = _supports_row(fact, hit) if hit and hit.row_evidence else _supports(fact)
        if (not period_ok or not supported or (hit and hit.unit and hit.unit != fact.unit)):
            hint = ""
            if hit and hit.row_evidence:
                hint = ("。请选择准确的指标行，营业收入与营业总收入不可混用。quote 逐字复制该行完整指标和两期数值，"
                        "保留千位逗号，value 去掉千位逗号，basis 按行口径填写，省略 restated。")
            errors.append(f"{fact.id} 的年度、指标、数值、单位或口径缺少直接依据{hint}")
    return errors


@obs.observed("verification.check_amounts", count=True)
def check_amounts(answer: Answer, calculations: tuple[str, ...]) -> list[str]:
    """检查正文中显式的金额与百分数。语义归属仍需结合评审判断。"""
    # 原表可以千元列报，正文核验不改变跨期计算的单位契约。
    scales = SCALES
    pattern = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*(亿元|万元|千元|元|[%％])")

    def normalized(value, unit):
        """将支持的金额统一换算为元，百分数保留原单位。"""
        return (value * scales[unit], "元") if unit in scales else (value, unit.replace("％", "%"))

    # 允许的数值来自结构化事实和程序重算结果。集合不记录数值属于哪家公司。
    valid = {normalized(f.value, f.unit) for f in answer.facts}
    decline = re.compile(r"(?:下降|减少|降低|下滑|降幅)(?:了|为|约|约为)?\s*$")

    def amounts(plain):
        for match in pattern.finditer(plain):
            n, u = match.groups()
            value = Decimal(n)
            if u in ("%", "％") and decline.search(plain[:match.start()]):
                if n.startswith(("-", "+")):
                    yield n, u, None
                    continue
                value = -value
            yield n, u, normalized(value, u)

    for line in calculations:
        valid.update(v for _, _, v in amounts(line) if v is not None)
    # 同时扫描正文与局限说明，防止在说明中引入未经核对的金额。
    for text in (answer.text, *answer.limitations):
        # Markdown 加粗可能只包裹金额，核验时还原数值和单位的相邻关系。
        plain = text.translate(str.maketrans("", "", ",，*_`~"))
        for n, u, value in amounts(plain):
            if value not in valid:
                return [f"正文中的 {n[:40]}{u} 没有匹配的已核验事实或计算结果。"
                        "请删除额外换算、约数、比较列和自行计算的金额，只保留已有事实的精确原值。"]
    return []


@obs.observed("verification.check_lineage", count=True)
def check_lineage(answer: Answer, delivery: "Delivery", task: TaskRequirements,
                  proofs: dict[tuple[str, str], str] | None = None) -> list[str]:
    """交付前复核来源、换算、结果和每个原始图表点的顺序。"""
    from reportweave.domain.finance.comparison import compare, converted_base, UnconfirmedBasis

    facts = {f.id: f for f in answer.facts}
    if delivery.facts != tuple(answer.facts) or len(delivery.computation_records) != len(delivery.calculations):
        return ["计算或事实记录缺失"]
    # 即使数值相同，调换事实或引用其他比较项仍是错误的血缘。
    missing = answer.unavailable | answer.pending_ids
    expected_pairs = [(f"calc_{i}", (p.left, p.right), "difference" if p.operation == "compare" else p.operation)
                      for i, p in enumerate(task.comparisons) if not {p.left, p.right} & missing]
    proofs = proofs or {}
    # 被标记为不可计算的项也要复查，防止绕过有效计算。
    expected_blocked = []
    for key, (a, b), op in expected_pairs:
        try:
            compare(facts[a], facts[b], op, verified_columns=bool(proofs.get((a, b))))
        except UnconfirmedBasis:
            expected_blocked.append(key)
    if tuple(expected_blocked) != delivery.blocked:
        return ["缺少可比性说明"]
    expected_pairs = [item for item in expected_pairs if item[0] not in expected_blocked]
    if [(r.id, r.operand_fact_ids, r.operation) for r in delivery.computation_records] != expected_pairs:
        return ["计算记录与任务要求不一致"]
    for record in delivery.computation_records:
        a, b = record.operand_fact_ids
        if a == b or a not in facts or b not in facts:
            return ["计算操作数无效"]
        left, right = facts[a], facts[b]
        proof = proofs.get((a, b))
        if (record.comparative_row != proof or record.base_value != converted_base(left, right)
                or (record.result, record.unit) != compare(left, right, record.operation, verified_columns=bool(proof))):
            return ["计算结果或单位不一致"]
    # 从已校验的事实及操作数重建完整映射，连同标签、顺序和单位一起比较。
    from reportweave.application.answering.charts import chart_with_sources
    chart, sources = chart_with_sources(answer, delivery.computation_records)
    if delivery.chart != chart or delivery.point_sources != sources:
        return ["图表点位、数值或来源不一致"]
    return []
