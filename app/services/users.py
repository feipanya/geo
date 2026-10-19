"""用户与权限（H-05，《管理端功能设计》§7.2）：内部账号与客户账号分开管理，只给 owner。

- 停用即吊销全部会话；不能停用自己——发起操作的 owner 始终可用，系统里就总留着一个 owner
- 内部账号只增删某个客户下的 operator / reviewer；owner 只经邀请或 CLI `create-owner` 产生，这里不授予也不撤销
- 客户账号可以解除绑定，不能直接改绑：换客户 = 解除后重新邀请（邀请时校验账号类型与绑定，见 auth）
- 角色变化下一个请求就生效（每个请求都从库里读角色，《开发执行方案》§1.3）；全部写审计日志
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.timeutil import utcnow
from app.db.models import AppUser, Invitation, UserSession, UserWorkspaceRole, Workspace
from app.db.session import system_session
from app.services.audit import Action, Actor, record
from app.services.permissions import Role

INTERNAL_WORKSPACE_ROLES = (Role.OPERATOR, Role.REVIEWER)


@dataclass(frozen=True)
class RoleItem:
    id: int
    role: str
    workspace_id: int | None
    workspace_name: str | None


@dataclass(frozen=True)
class UserItem:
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
    roles: list[RoleItem]


@dataclass(frozen=True)
class InvitationItem:
    id: int
    email: str
    role: str
    workspace_id: int | None
    workspace_name: str | None
    invited_by: str | None
    created_at: datetime
    expires_at: datetime


def _items(s: Session, users: list[AppUser]) -> list[UserItem]:
    now = utcnow()
    ids = [u.id for u in users]
    roles: dict[int, list[RoleItem]] = {i: [] for i in ids}
    rows = s.execute(
        select(UserWorkspaceRole.id, UserWorkspaceRole.user_id, UserWorkspaceRole.role,
               UserWorkspaceRole.workspace_id, Workspace.name)
        .outerjoin(Workspace, Workspace.id == UserWorkspaceRole.workspace_id)
        .where(UserWorkspaceRole.user_id.in_(ids))
        .order_by(UserWorkspaceRole.workspace_id.nulls_first(), UserWorkspaceRole.role)
    ).all()  # fmt: skip
    for rid, uid, role, ws, ws_name in rows:
        roles[uid].append(RoleItem(rid, role, ws, ws_name))
    sessions = dict(
        s.execute(
            select(UserSession.user_id, func.count())
            .where(UserSession.user_id.in_(ids), UserSession.revoked_at.is_(None), UserSession.expires_at > now)
            .group_by(UserSession.user_id)
        ).all()
    )
    return [
        UserItem(
            id=u.id,
            email=u.email,
            display_name=u.display_name,
            user_type=u.user_type,
            is_active=u.is_active,
            mfa_enabled=u.mfa_enabled,
            locked=bool(u.locked_until and u.locked_until > now),
            last_login_at=u.last_login_at,
            created_at=u.created_at,
            active_sessions=sessions.get(u.id, 0),
            roles=roles[u.id],
        )  # fmt: skip
        for u in users
    ]


def list_users(user_type: str) -> list[UserItem]:
    with system_session() as s:
        users = list(
            s.scalars(
                select(AppUser)
                .where(AppUser.user_type == user_type, AppUser.deleted_at.is_(None))
                .order_by(AppUser.is_active.desc(), AppUser.created_at)
            )
        )
        return _items(s, users)


def _user_or_404(s: Session, user_id: int) -> AppUser:
    user = s.get(AppUser, user_id, with_for_update=True)
    if user is None or user.deleted_at is not None:
        raise NotFound("账号不存在")
    return user


def _is_owner(s: Session, user_id: int) -> bool:
    return bool(
        s.scalar(
            select(func.count())
            .select_from(UserWorkspaceRole)
            .where(UserWorkspaceRole.user_id == user_id, UserWorkspaceRole.role == Role.OWNER)
        )
    )


def _one(user_id: int) -> UserItem:
    with system_session() as s:
        return _items(s, [s.get(AppUser, user_id)])[0]


def update_user(
    user_id: int, actor: Actor, *, display_name: str | None = None, is_active: bool | None = None
) -> UserItem:
    with system_session() as s, s.begin():
        user = _user_or_404(s, user_id)
        changes: dict[str, object] = {}
        if display_name is not None and display_name.strip() and display_name.strip() != user.display_name:
            changes["display_name"] = [user.display_name, display_name.strip()]
            user.display_name = display_name.strip()
        if is_active is not None and is_active != user.is_active:
            if not is_active:
                if user.id == actor.user_id:
                    raise Conflict("不能停用自己的账号", code="SELF_DISABLE")
                s.execute(
                    update(UserSession)
                    .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
                    .values(revoked_at=utcnow())
                )
            changes["is_active"] = [user.is_active, is_active]
            user.is_active = is_active
        if changes:
            user.updated_at = utcnow()
    if changes:
        record(Action.PERMISSION_CHANGE, actor, object_type="app_user", object_id=user_id,
               detail={"op": "update_user", "changes": changes})  # fmt: skip
    return _one(user_id)


def add_role(user_id: int, workspace_id: int, role: Role, actor: Actor) -> UserItem:
    if role not in INTERNAL_WORKSPACE_ROLES:
        raise Unprocessable("这里只能授予 operator 或 reviewer；owner 与客户账号都经邀请产生", code="ROLE_NOT_ALLOWED")
    with system_session() as s, s.begin():
        user = _user_or_404(s, user_id)
        if user.user_type != "internal":
            raise Conflict("客户账号不能授予内部角色", code="USER_TYPE_MISMATCH")
        if _is_owner(s, user.id):
            raise Conflict("owner 已有全部客户的权限", code="ALREADY_OWNER")
        ws = s.get(Workspace, workspace_id)
        if ws is None or ws.deleted_at is not None:
            raise NotFound("客户不存在")
        exists = s.scalar(
            select(UserWorkspaceRole.id).where(
                UserWorkspaceRole.user_id == user.id,
                UserWorkspaceRole.workspace_id == workspace_id,
                UserWorkspaceRole.role == role.value,
            )
        )
        if exists:
            raise Conflict("该账号在这个客户下已有这个角色", code="ROLE_EXISTS")
        s.add(UserWorkspaceRole(user_id=user.id, workspace_id=workspace_id, role=role.value))
    record(Action.PERMISSION_CHANGE, actor, workspace_id=workspace_id, object_type="app_user", object_id=user_id,
           detail={"op": "add_role", "role": role.value})  # fmt: skip
    return _one(user_id)


def remove_role(user_id: int, role_id: int, actor: Actor) -> UserItem:
    with system_session() as s, s.begin():
        _user_or_404(s, user_id)
        row = s.get(UserWorkspaceRole, role_id)
        if row is None or row.user_id != user_id:
            raise NotFound("角色不存在")
        if row.role == Role.OWNER:
            raise Conflict("owner 不能在这里撤销", code="OWNER_ROLE")
        ws, role = row.workspace_id, row.role
        s.delete(row)
    record(Action.PERMISSION_CHANGE, actor, workspace_id=ws, object_type="app_user", object_id=user_id,
           detail={"op": "remove_role", "role": role})  # fmt: skip
    return _one(user_id)


def pending_invitations() -> list[InvitationItem]:
    now = utcnow()
    with system_session() as s:
        inviter = AppUser.__table__.alias("inviter")
        rows = s.execute(
            select(Invitation, Workspace.name, inviter.c.email)
            .outerjoin(Workspace, Workspace.id == Invitation.workspace_id)
            .outerjoin(inviter, inviter.c.id == Invitation.invited_by)
            .where(Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None), Invitation.expires_at > now)
            .order_by(Invitation.created_at.desc())
        ).all()
    return [
        InvitationItem(inv.id, inv.email, inv.role, inv.workspace_id, ws_name, by, inv.created_at, inv.expires_at)
        for inv, ws_name, by in rows
    ]


def revoke_invitation(invitation_id: int, actor: Actor) -> None:
    with system_session() as s, s.begin():
        inv = s.get(Invitation, invitation_id, with_for_update=True)
        if inv is None:
            raise NotFound("邀请不存在")
        if inv.accepted_at is not None:
            raise Conflict("邀请已被接受，不能撤销；要收回权限请在账号上操作", code="INVITATION_ACCEPTED")
        if inv.revoked_at is None:
            inv.revoked_at = utcnow()
        ws, email = inv.workspace_id, inv.email
    record(Action.PERMISSION_CHANGE, actor, workspace_id=ws, object_type="invitation", object_id=invitation_id,
           detail={"op": "revoke_invitation", "email": email})  # fmt: skip
