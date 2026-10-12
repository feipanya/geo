"""/api/system/*（仅 owner，《API 接口规范》§8）。M0 只做邀请与强制下线。"""

from datetime import datetime

from fastapi import APIRouter, Path
from pydantic import BaseModel, EmailStr

from app.api.deps import ActorDep, OwnerDep
from app.core.timeutil import utcnow
from app.services import auth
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
