"""/api/system/*（仅 owner，《API 接口规范》§8）。

M0：邀请与强制下线；M2：客户与套餐（H-01、H-02）；M5：用户与权限（H-05，内部 / 客户分栏）。
路径参数叫 ws_id 而不是 workspace_id：后者是 /api/admin 下「按客户作用域」的约定，越权测试按它枚举。
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, EmailStr, Field

from app.api.deps import ActorDep, OwnerDep
from app.core.money import to_api_str
from app.core.timeutil import biz_date, utcnow
from app.db.models import Workspace
from app.services import auth, users, workspaces
from app.services.permissions import Role

router = APIRouter(prefix="/api/system", tags=["system"])


class InvitationIn(BaseModel):
    email: EmailStr
    role: Role
    workspace_id: int | None = None


class InvitationOut(BaseModel):
    token: str
    expires_at: datetime


@router.post("/invitations", status_code=201)
def create_invitation(body: InvitationIn, _owner: OwnerDep, actor: ActorDep) -> InvitationOut:
    """返回的 token 只出现这一次，拼成邀请链接发给对方（邮件发送后续接入）。"""
    token = auth.create_invitation(body.email, body.role, body.workspace_id, actor)
    return InvitationOut(token=token, expires_at=utcnow() + auth.INVITATION_TTL)


class RevokeOut(BaseModel):
    revoked: int


@router.post("/users/{user_id}/sessions/revoke")
def revoke_sessions(_owner: OwnerDep, actor: ActorDep, user_id: int = Path(ge=1)) -> RevokeOut:
    """强制下线：该用户所有会话立即失效，下一个请求即 401（A-04）。"""
    return RevokeOut(revoked=auth.revoke_all_sessions(user_id, actor))


# ---- 用户与权限（H-05） ----------------------------------------------------------


class UserRoleOut(BaseModel):
    id: int
    role: str
    workspace_id: int | None
    workspace_name: str | None


class SystemUserOut(BaseModel):
    id: int
    email: str
    display_name: str
    user_type: str
    is_active: bool
    mfa_enabled: bool
    locked: bool
    last_login_at: datetime | None
    created_at: datetime
    active_sessions: int
    roles: list[UserRoleOut]


def _user_out(u: users.UserItem) -> SystemUserOut:
    return SystemUserOut(
        **{k: v for k, v in u.__dict__.items() if k != "roles"},
        roles=[UserRoleOut(**r.__dict__) for r in u.roles],
    )


@router.get("/users")
def list_users(_owner: OwnerDep, type: Literal["internal", "client"] = "internal") -> list[SystemUserOut]:
    """内部账号与客户账号分开列（分栏管理，避免误把客户账号提权）。"""
    return [_user_out(u) for u in users.list_users(type)]


class UserPatch(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    is_active: bool | None = None


@router.patch("/users/{user_id}")
def update_user(body: UserPatch, _owner: OwnerDep, actor: ActorDep, user_id: int = Path(ge=1)) -> SystemUserOut:
    """停用即强制下线；不能停用自己（409，所以始终留着一个可用的 owner）。"""
    return _user_out(users.update_user(user_id, actor, display_name=body.display_name, is_active=body.is_active))


class UserRoleIn(BaseModel):
    workspace_id: int = Field(ge=1)
    role: Literal["operator", "reviewer"]


@router.post("/users/{user_id}/roles", status_code=201)
def add_user_role(body: UserRoleIn, _owner: OwnerDep, actor: ActorDep, user_id: int = Path(ge=1)) -> SystemUserOut:
    """给内部账号加某个客户下的 operator / reviewer；客户账号 409。"""
    return _user_out(users.add_role(user_id, body.workspace_id, Role(body.role), actor))


@router.delete("/users/{user_id}/roles/{role_id}")
def remove_user_role(
    _owner: OwnerDep, actor: ActorDep, user_id: int = Path(ge=1), role_id: int = Path(ge=1)
) -> SystemUserOut:
    """撤销 operator / reviewer，或解除客户账号与客户的绑定；owner 不能在这里撤销（409）。"""
    return _user_out(users.remove_role(user_id, role_id, actor))


class PendingInvitationOut(BaseModel):
    id: int
    email: str
    role: str
    workspace_id: int | None
    workspace_name: str | None
    invited_by: str | None
    created_at: datetime
    expires_at: datetime


@router.get("/invitations")
def list_invitations(_owner: OwnerDep) -> list[PendingInvitationOut]:
    """还没接受、没撤销、没过期的邀请。"""
    return [PendingInvitationOut(**i.__dict__) for i in users.pending_invitations()]


@router.delete("/invitations/{invitation_id}", status_code=204)
def revoke_invitation(_owner: OwnerDep, actor: ActorDep, invitation_id: int = Path(ge=1)) -> None:
    """撤销后链接立即失效；已接受的邀请 409。"""
    users.revoke_invitation(invitation_id, actor)


# ---- 客户与套餐（H-01、H-02） --------------------------------------------------

WsId = Annotated[int, Path(ge=1)]
QuotaAction = Literal["alert", "downgrade", "stop"]


class WorkspaceFields(BaseModel):
    industry: str | None = Field(default=None, max_length=50)
    contact_name: str | None = Field(default=None, max_length=50)
    contact_email: EmailStr | None = None
    plan_name: str | None = Field(default=None, max_length=50)
    monthly_quota: int | None = Field(default=None, ge=0, le=10_000_000)
    service_fee: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    service_start: date | None = None
    service_end: date | None = None
    quota_action: QuotaAction = "alert"
    data_retain_days: int = Field(default=90, ge=0, le=3650)
    note: str | None = Field(default=None, max_length=2000)


class WorkspaceIn(WorkspaceFields):
    name: str = Field(min_length=1, max_length=100)
    slug: str | None = Field(default=None, max_length=40)


class WorkspacePatch(BaseModel):
    """只改传了的字段；传 null 表示清空。"""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    industry: str | None = Field(default=None, max_length=50)
    contact_name: str | None = Field(default=None, max_length=50)
    contact_email: EmailStr | None = None
    plan_name: str | None = Field(default=None, max_length=50)
    monthly_quota: int | None = Field(default=None, ge=0, le=10_000_000)
    service_fee: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    service_start: date | None = None
    service_end: date | None = None
    quota_action: QuotaAction | None = None
    data_retain_days: int | None = Field(default=None, ge=0, le=3650)
    note: str | None = Field(default=None, max_length=2000)


class WorkspaceOut(BaseModel):
    id: int
    name: str
    slug: str
    status: str
    allowed_transitions: list[str]
    industry: str | None
    contact_name: str | None
    contact_email: str | None
    plan_name: str | None
    monthly_quota: int | None
    service_fee: str | None  # 金额一律字符串（《API 接口规范》§1.6）
    service_start: date | None
    service_end: date | None
    days_to_service_end: int | None
    quota_action: str
    data_retain_days: int
    note: str | None
    created_at: datetime
    terminated_at: datetime | None  # 数据保留期从这一刻算起（M6，H-04）
    retain_until: date | None  # 保留期截止日：已终止、数据还没删的客户才有
    retain_days_left: int | None  # 负数 = 已过截止日
    data_deleted_at: datetime | None  # 客户数据删除完成的时间（M6，H-20）


class WorkspaceListItem(WorkspaceOut):
    brand_count: int
    account_count: int
    month_calls: int
    month_cost: str


class WorkspaceStatusIn(BaseModel):
    status: Literal["trial", "active", "suspended", "terminated", "archived"]
    reason: str | None = Field(default=None, max_length=500)


def _ws_out(ws: Workspace) -> dict:
    until = workspaces.retain_until(ws)
    return dict(
        id=ws.id, name=ws.name, slug=ws.slug, status=ws.status,
        allowed_transitions=sorted(workspaces.TRANSITIONS[ws.status]), industry=ws.industry,
        contact_name=ws.contact_name, contact_email=ws.contact_email, plan_name=ws.plan_name,
        monthly_quota=ws.monthly_quota,
        service_fee=None if ws.service_fee is None else str(ws.service_fee.quantize(Decimal("0.01"))),
        service_start=ws.service_start, service_end=ws.service_end,
        days_to_service_end=None if ws.service_end is None else (ws.service_end - biz_date()).days,
        quota_action=ws.quota_action, data_retain_days=ws.data_retain_days, note=ws.note, created_at=ws.created_at,
        terminated_at=ws.terminated_at, retain_until=until,
        retain_days_left=None if until is None else (until - biz_date()).days, data_deleted_at=ws.data_deleted_at,
    )  # fmt: skip


@router.get("/workspaces")
def list_workspaces(_owner: OwnerDep, include_archived: bool = False) -> list[WorkspaceListItem]:
    """客户列表：名称 / 状态 / 服务期 / 套餐 / 本月消耗 / 配额 / 品牌数 / 账号数。"""
    return [
        WorkspaceListItem(
            **_ws_out(r.ws),
            brand_count=r.brand_count,
            account_count=r.account_count,
            month_calls=r.month_calls,
            month_cost=to_api_str(r.month_cost),
        )  # fmt: skip
        for r in workspaces.list_workspaces(include_archived=include_archived)
    ]


@router.post("/workspaces", status_code=201)
def create_workspace(body: WorkspaceIn, _owner: OwnerDep, actor: ActorDep) -> WorkspaceOut:
    return WorkspaceOut(**_ws_out(workspaces.create_workspace(body.model_dump(), actor)))


@router.get("/workspaces/expiring")
def expiring_workspaces(_owner: OwnerDep, days: int = Query(default=30, ge=0, le=365)) -> list[WorkspaceOut]:
    """服务期在 N 天内到期或已过期、仍在试用 / 正式中的客户（H-03），最早到期的在前。

    固定路径必须写在 /workspaces/{ws_id} 之前，否则会被当成 ws_id 校验失败。"""
    return [WorkspaceOut(**_ws_out(ws)) for ws in workspaces.expiring(days)]


class RetentionExportOut(BaseModel):
    id: int
    status: str
    created_at: datetime
    downloaded: bool


class WorkspaceRetentionOut(WorkspaceOut):
    latest_export: RetentionExportOut | None  # 最近一次导出：删除前要求下载过一份（第 3 批）


@router.get("/workspaces/retention")
def retention_workspaces(_owner: OwnerDep) -> list[WorkspaceRetentionOut]:
    """已终止、数据还没删的客户：保留期截止日与剩余天数（负数 = 已过），截止日早的在前（M6，H-04）。
    到期不自动删除，每天提醒（evaluate-alerts）。固定路径写在 /workspaces/{ws_id} 之前。"""
    out = []
    for r in workspaces.retention():
        e = r.latest_export
        export = RetentionExportOut(id=e.id, status=e.status, created_at=e.created_at,
                                    downloaded=e.download_count > 0) if e else None  # fmt: skip
        out.append(WorkspaceRetentionOut(**_ws_out(r.ws), latest_export=export))
    return out


@router.get("/workspaces/{ws_id}")
def get_workspace(_owner: OwnerDep, ws_id: WsId) -> WorkspaceOut:
    return WorkspaceOut(**_ws_out(workspaces.get_workspace(ws_id)))


@router.patch("/workspaces/{ws_id}")
def update_workspace(body: WorkspacePatch, _owner: OwnerDep, actor: ActorDep, ws_id: WsId) -> WorkspaceOut:
    changes = body.model_dump(exclude_unset=True)
    for required in ("name", "quota_action", "data_retain_days"):  # 这几项不能清空，传 null 视为不改
        if changes.get(required, "") is None:
            changes.pop(required)
    return WorkspaceOut(**_ws_out(workspaces.update_workspace(ws_id, changes, actor)))


@router.post("/workspaces/{ws_id}/status")
def change_workspace_status(body: WorkspaceStatusIn, _owner: OwnerDep, actor: ActorDep, ws_id: WsId) -> WorkspaceOut:
    """状态机流转：不允许的流转返回 409，并在 detail 里给出当前状态可去的状态。"""
    return WorkspaceOut(**_ws_out(workspaces.change_status(ws_id, body.status, actor, body.reason)))
