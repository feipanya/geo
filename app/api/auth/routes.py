"""/api/auth/*（《API 接口规范》§2）。

Access Token 走 Authorization 头；Refresh Token 只放 HttpOnly + SameSite=Strict Cookie，
路径限定 /api/auth，前端脚本读不到。
"""

from fastapi import APIRouter, Cookie, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field

from app.api.deps import ActorDep, CurrentUserDep, client_meta
from app.config import get_settings
from app.core.errors import Unauthorized
from app.services import auth

router = APIRouter(prefix="/api/auth", tags=["auth"])
REFRESH_COOKIE = "geo_refresh"
_bearer = HTTPBearer(auto_error=False)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)
    mfa_code: str | None = Field(default=None, max_length=10)
    recovery_code: str | None = Field(default=None, max_length=20)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user_type: str  # internal / client


def _set_refresh_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        REFRESH_COOKIE,
        token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/api/auth",
        max_age=settings.refresh_token_ttl_days * 86400,
    )


def _token_out(response: Response, tokens: auth.Tokens) -> TokenOut:
    _set_refresh_cookie(response, tokens.refresh_token)
    return TokenOut(access_token=tokens.access_token, expires_in=tokens.expires_in, user_type=tokens.user_type)


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response) -> TokenOut:
    ip, ua = client_meta(request)
    tokens = auth.login(
        body.email, body.password, mfa_code=body.mfa_code, recovery_code=body.recovery_code, ip=ip, user_agent=ua
    )
    return _token_out(response, tokens)


@router.post("/refresh")
def refresh(response: Response, geo_refresh: str | None = Cookie(default=None)) -> TokenOut:
    if not geo_refresh:
        raise Unauthorized("登录已过期，请重新登录", code="REFRESH_INVALID")
    return _token_out(response, auth.refresh(geo_refresh))


@router.post("/logout", status_code=204)
def logout(user: CurrentUserDep, actor: ActorDep, response: Response) -> None:
    auth.logout(user, actor)
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth")


class WorkspaceRoleOut(BaseModel):
    workspace_id: int
    roles: list[str]


class MeOut(BaseModel):
    id: int
    email: str
    display_name: str
    user_type: str
    is_owner: bool
    workspaces: list[WorkspaceRoleOut]


@router.get("/me")
def me(user: CurrentUserDep) -> MeOut:
    return MeOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        user_type=user.user_type,
        is_owner=user.is_owner,
        workspaces=[
            WorkspaceRoleOut(workspace_id=ws, roles=sorted(r)) for ws, r in sorted(user.workspace_roles.items())
        ],
    )


class AcceptInvitationIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=1, max_length=256)
    display_name: str | None = Field(default=None, max_length=100)


@router.post("/invitation/accept", status_code=204)
def accept_invitation(body: AcceptInvitationIn, request: Request) -> None:
    ip, ua = client_meta(request)
    auth.accept_invitation(body.token, body.password, body.display_name, ip=ip, user_agent=ua)


class ChangePasswordIn(BaseModel):
    old_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


@router.post("/password/change", status_code=204)
def change_password(body: ChangePasswordIn, user: CurrentUserDep, actor: ActorDep) -> None:
    auth.change_password(user, body.old_password, body.new_password, actor)


# ---- MFA：首次登录的 owner 用 setup_token，已登录用户用 access token ---------------


def _mfa_subject(setup_token: str | None, creds: HTTPAuthorizationCredentials | None) -> tuple[int, bool]:
    """返回 (user_id, 是否首次登录绑定)。"""
    if setup_token:
        return auth.user_id_from_setup_token(setup_token), True
    if creds is None:
        raise Unauthorized()
    return auth.resolve_access_token(creds.credentials).id, False


class MfaSetupIn(BaseModel):
    setup_token: str | None = None


class MfaSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


@router.post("/mfa/setup")
def mfa_setup(body: MfaSetupIn, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> MfaSetupOut:
    user_id, _ = _mfa_subject(body.setup_token, creds)
    secret, uri = auth.mfa_setup(user_id)
    return MfaSetupOut(secret=secret, otpauth_uri=uri)


class MfaVerifyIn(BaseModel):
    code: str = Field(min_length=6, max_length=10)
    setup_token: str | None = None


class MfaVerifyOut(BaseModel):
    recovery_codes: list[str] = Field(description="只展示这一次，请存进密码管理器")
    access_token: str | None = None
    token_type: str | None = None
    expires_in: int | None = None


@router.post("/mfa/verify")
def mfa_verify(
    body: MfaVerifyIn,
    request: Request,
    response: Response,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> MfaVerifyOut:
    user_id, first_login = _mfa_subject(body.setup_token, creds)
    ip, ua = client_meta(request)
    codes, tokens = auth.mfa_verify(user_id, body.code, issue_login=first_login, ip=ip, user_agent=ua)
    if tokens is None:
        return MfaVerifyOut(recovery_codes=codes)
    _set_refresh_cookie(response, tokens.refresh_token)
    return MfaVerifyOut(
        recovery_codes=codes, access_token=tokens.access_token, token_type="bearer", expires_in=tokens.expires_in
    )


class RegenerateCodesIn(BaseModel):
    mfa_code: str = Field(min_length=6, max_length=10)


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


@router.post("/mfa/recovery-codes")
def regenerate_recovery_codes(body: RegenerateCodesIn, user: CurrentUserDep, actor: ActorDep) -> RecoveryCodesOut:
    return RecoveryCodesOut(recovery_codes=auth.regenerate_recovery_codes(user, body.mfa_code, actor))
