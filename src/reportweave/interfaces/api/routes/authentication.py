from fastapi import APIRouter, Request, Response

from reportweave.infrastructure.database.repositories.users import UserRepository
from reportweave.infrastructure.database.repositories.role_assignments import RoleAssignmentRepository
from ..dependencies import Services, Token
from ..schemas.authentication import Change, Login, LoginView, IdentityView
from ..security import COOKIE, set_cookie

router = APIRouter(prefix="/auth", tags=["登录"])


@router.post("/login", response_model=LoginView)
def login(body: Login, request: Request, response: Response, services: Services):
    """只允许浏览器通过 Cookie 持有凭证。"""
    request.app.state.limiter.check(request.client.host if request.client else "unknown")
    result = services.auth.login(body.username, body.password.get_secret_value())
    set_cookie(response, result.token.get_secret_value(), request.app.state.settings.secure,
               int(services.auth.ttl.total_seconds()))
    return {"expires_at": result.expires_at, "must_change_password": result.must_change_password}


@router.get("/me", response_model=IdentityView)
def me(services: Services, token: Token):
    """首次改密前不开放业务身份。"""
    with services.db.sessions() as s:
        identity = services.auth.authenticate_in(s, token)
        user = UserRepository(s).get_by_id(identity.user_id)
        return {"id": user.id, "username": user.username, "display_name": user.display_name,
                "permissions": sorted(RoleAssignmentRepository(s).permissions(user.id))}


@router.post("/logout", status_code=204)
def logout(services: Services, token: Token, response: Response):
    """撤销当前设备并清空客户端凭证。"""
    services.auth.logout(token)
    response.delete_cookie(COOKIE)


@router.post("/change-password", status_code=204)
def change_password(body: Change, services: Services, token: Token, response: Response):
    """首次及主动改密均要求重新登录。"""
    services.auth.change_password(token, body.old_password.get_secret_value(), body.password.get_secret_value())
    response.delete_cookie(COOKIE)
