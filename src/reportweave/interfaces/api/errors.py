from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from reportweave.infrastructure.database.repositories.job_queue import QueueFull, InProgress, RequestConflict
from reportweave.domain.access import AccessDenied
from reportweave.domain.auth import AuthenticationError, PasswordChangeRequired


def register_errors(app):
    """统一映射业务错误，不回显请求值、数据库连接和文件路径。"""
    mapping = {
        QueueFull: (429, "请求频率或队列达到上限"),
        InProgress: (409, "请求处理中"),
        RequestConflict: (409, "幂等键与问题冲突"),
        RequestValidationError: (422, "请求参数无效"),
        PasswordChangeRequired: (403, "请先修改密码"),
        AuthenticationError: (401, "身份验证失败"),
        AccessDenied: (403, "操作被拒绝"),
        LookupError: (404, "资源不可用"),
        IntegrityError: (409, "数据冲突"),
        SQLAlchemyError: (503, "数据库暂不可用"),
        TimeoutError: (504, "运行超时"),
        ValueError: (422, "参数或资源无效"),
        RuntimeError: (503, "当前无法完成请求"),
        OSError: (503, "资源暂不可用"),
        Exception: (500, "服务内部错误"),
    }

    async def handle(request: Request, exc: Exception):
        """优先匹配专用异常，统一禁用敏感响应缓存。"""
        code, detail = next(v for k, v in mapping.items() if isinstance(exc, k))
        if type(exc) is ValueError and str(exc) == "用户名已存在":
            code, detail = 409, "用户名已存在"
        return JSONResponse({"detail": detail}, status_code=code, headers={"Cache-Control": "no-store"})

    for cls in mapping:
        app.add_exception_handler(cls, handle)
