"""请求级依赖：当前用户、workspace 作用域会话、功能点权限（A-08、H-06）。

- endpoint 拿不到裸 session：只能经 workspace_access 取得已注入租户上下文的会话
- 跨 workspace 一律 404，不暴露资源是否存在；同一 workspace 内缺功能点才是 403
- 带事务的依赖必须 scope="function"：默认的 "request" 会在响应发出之后才提交，
  提交失败时客户端已经收到 200（已核实 FastAPI 0.143 的行为）
"""

import ipaddress
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Path, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.errors import Forbidden, NotFound, Unauthorized
from app.db.models import Workspace
from app.db.session import workspace_session
from app.services import auth
from app.services.audit import Actor, record_client_access
from app.services.auth import CurrentUser
from app.services.permissions import Perm, allowed

_bearer = HTTPBearer(auto_error=False)


def client_meta(request: Request) -> tuple[str | None, str | None]:
    """真实 IP 由 uvicorn --proxy-headers 从 Nginx 的 X-Forwarded-For 还原。

    不是合法 IP 的值（Unix socket、畸形代理头）记为 NULL：库里是 INET 列，写入非法值会让整个请求失败。
    """
    host = request.client.host if request.client else None
    try:
        ip = str(ipaddress.ip_address(host)) if host else None
    except ValueError:
        ip = None
    return ip, (request.headers.get("user-agent") or "")[:500] or None


def get_current_user(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> CurrentUser:
    if creds is None:
        raise Unauthorized()
    return auth.resolve_access_token(creds.credentials)


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]


def actor_of(request: Request, user: CurrentUserDep) -> Actor:
    ip, ua = client_meta(request)
    return user.actor(ip, ua)


ActorDep = Annotated[Actor, Depends(actor_of)]


def require_owner(user: CurrentUserDep) -> CurrentUser:
    if not user.is_owner:
        raise Forbidden()
    return user


OwnerDep = Annotated[CurrentUser, Depends(require_owner)]


def require_internal(user: CurrentUserDep) -> CurrentUser:
    """客户账号只走 /api/client（M5）。main.py 把它挂在整个 /api/admin 上，先于端点自己的依赖执行：
    客户角色带「查看监测数据」功能点，单靠功能点挡不住；统一 403，不论路径里的资源属于谁、存不存在。"""
    if user.user_type != "internal":
        raise Forbidden()
    return user


InternalUser = Annotated[CurrentUser, Depends(require_internal)]


@dataclass(frozen=True)
class WorkspaceAccess:
    user: CurrentUser
    workspace_id: int
    roles: frozenset[str]
    session: Session


def workspace_access(
    request: Request, user: CurrentUserDep, workspace_id: int = Path(ge=1)
) -> Iterator[WorkspaceAccess]:
    roles = user.roles_in(workspace_id)
    if not roles:
        raise NotFound()
    if user.user_type == "internal":  # 内部人员访问客户数据要留痕（A-11），按 用户×客户×天 去重
        ip, ua = client_meta(request)
        record_client_access(user.actor(ip, ua), workspace_id)
    session = workspace_session(workspace_id)
    with session, session.begin():
        ws = session.get(Workspace, workspace_id)
        if ws is None or ws.deleted_at is not None or ws.data_deleted_at is not None:  # 数据已删除（M6）：不能再往里写
            raise NotFound()
        yield WorkspaceAccess(user=user, workspace_id=workspace_id, roles=roles, session=session)


@dataclass(frozen=True)
class ClientAccess:
    """客户账号的作用域（/api/client，M5）：客户从账号的绑定推出，路径里不带客户——没有可以探测的参数。"""

    user: CurrentUser
    workspace_id: int
    workspace_name: str
    session: Session


SERVICE_ENDED_STATUSES = ("terminated", "archived")


def client_access(user: CurrentUserDep) -> Iterator[ClientAccess]:
    if user.user_type != "client":
        raise Forbidden("客户视图只给客户账号")
    bound = [ws for ws, roles in user.workspace_roles.items() if "client" in roles]
    if len(bound) != 1:  # 一个客户账号只绑一个客户（迁移 015 的部分唯一索引）；解除绑定后为空
        raise Forbidden("这个账号还没有绑定客户，请联系服务方", code="CLIENT_UNBOUND")
    session = workspace_session(bound[0])
    with session, session.begin():
        ws = session.get(Workspace, bound[0])
        if ws is None or ws.deleted_at is not None or ws.status in SERVICE_ENDED_STATUSES:
            raise Forbidden("服务已结束，无法查看", code="SERVICE_ENDED")
        yield ClientAccess(user=user, workspace_id=ws.id, workspace_name=ws.name, session=session)


ClientDep = Annotated[ClientAccess, Depends(client_access, scope="function")]


def require(perm: Perm) -> Callable[..., WorkspaceAccess]:
    """端点声明需要的功能点：access: Annotated[WorkspaceAccess, Depends(require(Perm.X))]。"""

    def dependency(access: WorkspaceAccess = Depends(workspace_access, scope="function")) -> WorkspaceAccess:
        if not allowed(set(access.roles), perm):
            raise Forbidden()
        return access

    return dependency
