"""为每次运行创建独立的 LangChain 工具，避免跨用户共享授权范围。"""

from collections.abc import Mapping

from langchain_core.tools import StructuredTool
from pydantic import ValidationError

from reportweave.agent.tools.contracts import DeliverySearchInput, ListReportsInput, SearchReportInput, ToolError
from reportweave.agent.tools.report_tools import SearchService, list_reports, search_report_content
from reportweave.domain.report_scope import ReportScope


def _invalid_input(_: ValidationError) -> str:
    """LangChain 校验失败时返回安全的 JSON，不回显原始参数。"""
    return ToolError(code="invalid_input", message="参数无效，请检查工具允许的字段、类型和取值范围。").model_dump_json()


def _build_list_reports_tool(
    scope: ReportScope, company_names: Mapping[str, str] | None
) -> StructuredTool:
    # LangChain 会跳过空 Pydantic 模型的参数解析。传入 JSON Schema 并显式校验原参数。
    def run(**kwargs: object) -> str:
        ListReportsInput.model_validate(kwargs)
        return list_reports(scope, company_names=company_names).model_dump_json()

    return StructuredTool.from_function(
        func=run,
        name="list_reports",
        description="列出当前可查公司的证券代码、已有名称和年报年度。查询收录范围或不确定代码、年度时使用，无需参数。",
        args_schema=ListReportsInput.model_json_schema(),
        handle_validation_error=_invalid_input,
    )


def _build_search_report_tool(scope: ReportScope, search_service: SearchService, agent_delivery: bool) -> StructuredTool:
    schema = DeliverySearchInput if agent_delivery else SearchReportInput

    # 模型只填写当前模式的 Schema。交付意图不会转发给检索后端。
    def run(**kwargs: object) -> str:
        params = schema.model_validate(kwargs)
        return search_report_content(params, scope, search_service).model_dump_json()

    return StructuredTool.from_function(
        func=run,
        name="search_report_content",
        description=(
            "按证券代码和报告年度在一份年报中搜索正文或表格，返回相关内容和出处。"
            "report_year 指年报标题年度。reference_only 仅供定位，不能直接用作结论依据。"
        ),
        args_schema=schema,
        handle_validation_error=_invalid_input,
    )


def build_report_tools(
    scope: ReportScope,
    search_service: SearchService,
    *,
    company_names: Mapping[str, str] | None = None,
    agent_delivery: bool = False,
) -> list[StructuredTool]:
    """绑定服务端依赖并返回两个只读工具。注册时不执行检索。"""
    return [
        _build_list_reports_tool(scope, company_names),
        _build_search_report_tool(scope, search_service, agent_delivery),
    ]
