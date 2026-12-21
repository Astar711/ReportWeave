from fastapi import APIRouter, HTTPException, Path, Response

from reportweave.domain.report_scope import ScopedReport
from reportweave.domain.access import AccessDenied
from ..dependencies import Services, Token

router = APIRouter(prefix="/reports", tags=["年报"])


@router.get("")
def reports(services: Services, token: Token) -> tuple[ScopedReport, ...]:
    """仅列出可读且有效的年报全文。"""
    return services.reports.list_reports(token)


@router.get("/{version_id}")
def detail(version_id: str, services: Services, token: Token) -> ScopedReport:
    """只返回受权目录信息。"""
    try:
        return services.reports.get_report_detail(token, version_id)
    except AccessDenied:
        raise HTTPException(404, "资料不可用") from None


@router.get("/{version_id}/pages/{page}", response_class=Response,
            responses={200: {"content": {"image/png": {}}}})
def page(version_id: str, services: Services, token: Token, page: int = Path(ge=1)):
    """服务端定位归档，仅返回指定页的 PNG。"""
    try:
        image = services.reports.get_report_page(token, version_id, page)
    except AccessDenied:
        raise HTTPException(404, "资料不可用") from None
    return Response(image, media_type="image/png")
