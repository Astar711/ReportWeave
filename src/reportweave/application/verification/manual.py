"""从本轮授权回执构建人工复查材料。定位块始终独立于可引用事实。"""

from typing import TYPE_CHECKING, Literal

from pydantic import ValidationError

from reportweave.agent.tools.contracts import ReportSearchHit, DeliverySearchInput, SearchReportResult
from reportweave.domain.report_scope import ReportScope
from reportweave.domain.answers import Answer
from reportweave.domain.requirements import Contract, FactRequirement, TaskRequirements

if TYPE_CHECKING:
    from reportweave.agent.runtime.loop import RunResult


class ReviewMaterial(Contract):
    """保留工具返回的片段、页码和坐标，供用户核对 PDF。"""

    status: Literal["pending_review"] = "pending_review"
    requirement: FactRequirement
    report_year: int
    reason: str
    source: ReportSearchHit


def resolve_materials(task: TaskRequirements, answer: Answer, run: "RunResult",
                      scope: ReportScope) -> tuple[ReviewMaterial, ...]:
    if not answer.pending_review:
        return ()
    requirements = {r.id: r for r in task.facts}
    wanted = {(p.document_version_id, p.chunk_id) for p in answer.pending_review}
    found = {}
    for call, message in run.tool_exchanges():
        if call["name"] != "search_report_content":
            continue
        try:
            params = DeliverySearchInput.model_validate(call["args"])
            batch = SearchReportResult.model_validate_json(message.content)
        except ValidationError:
            continue
        version = scope.resolve(params.stock_code, params.report_year)
        for hit in batch.hits:
            key = (hit.document_version_id, hit.chunk_id)
            if key not in wanted:
                continue
            if version != hit.document_version_id or hit.usage != "reference_only":
                raise ValueError("复查材料须为本轮授权检索的 reference_only 块")
            record = (params.stock_code, params.report_year, hit)
            if found.setdefault(key, record) != record:
                raise ValueError("复查材料来源冲突")

    materials = []
    for item in answer.pending_review:
        req = requirements.get(item.fact_id)
        record = found.get((item.document_version_id, item.chunk_id))
        if not req or not record:
            raise ValueError("待核验项须对应已提取的事实 ID 和本轮定位块")
        code, year, hit = record
        if code != req.stock_code or year != (req.report_year or req.year):
            raise ValueError("待核验项的公司或来源年度不匹配")
        if req.metric not in "".join(hit.text.split()):
            raise ValueError("定位片段缺少待核验指标，请补查")
        reason = ("表格行列对应关系尚未核实，请对照原页检查年度、单位和金额。"
                  if hit.header_cells or hit.table_title else "该片段仅供定位，请对照原页核实指标和期间。")
        materials.append(ReviewMaterial(requirement=req, report_year=year, reason=reason, source=hit))
    return tuple(materials)
