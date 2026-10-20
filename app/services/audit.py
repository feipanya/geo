"""审计日志（A-11）：append-only，用独立事务写入。

独立事务的原因：登录失败、权限被拒这类事件发生时，主事务往往要回滚，审计记录不能跟着丢。
客户数据访问（view_client_data）按「用户 × 客户 × 天」去重，否则每个请求都写一条。
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import BIZ_TZ, biz_date, month_start, utcnow
from app.db.models import AuditLog, Workspace
from app.db.session import system_session

log = get_logger(__name__)


class Action(StrEnum):
    LOGIN = "login"
    LOGOUT = "logout"
    LOGIN_FAILED = "login_failed"
    ACCOUNT_LOCKED = "account_locked"
    EXPORT = "export"
    PERMISSION_CHANGE = "permission_change"
    CONFIG_CHANGE = "config_change"
    DELETE = "delete"
    VIEW_CLIENT_DATA = "view_client_data"
    INVITATION_CREATED = "invitation_created"
    INVITATION_ACCEPTED = "invitation_accepted"
    PASSWORD_CHANGED = "password_changed"
    MFA_ENABLED = "mfa_enabled"
    MFA_RESET = "mfa_reset"
    RECOVERY_CODE_USED = "recovery_code_used"
    RECOVERY_CODES_REGENERATED = "recovery_codes_regenerated"
    SESSIONS_REVOKED = "sessions_revoked"
    MONITOR_RUN_NOW = "monitor_run_now"
    ALERT_TEST = "alert_test"
    REPORT_REVIEW = "report_review"  # 复盘报告（M5）：标记已审 / 发布 / 撤回发布
    REPORT_PUBLISH = "report_publish"
    REPORT_WITHDRAW = "report_withdraw"
    REPORT_PUSH = "report_push"  # 推送给客户的渠道（M5 第 6 批）：只记各渠道成败，不记地址


@dataclass(frozen=True)
class Actor:
    user_id: int | None
    email: str | None
    ip: str | None = None
    user_agent: str | None = None


CLI_ACTOR = Actor(user_id=None, email="cli@server")


def record(
    action: Action,
    actor: Actor,
    *,
    workspace_id: int | None = None,
    object_type: str | None = None,
    object_id: str | int | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    with system_session() as s, s.begin():
        add(s, action, actor, workspace_id=workspace_id, object_type=object_type, object_id=object_id, detail=detail)


def add(
    s: Session,
    action: Action,
    actor: Actor,
    *,
    workspace_id: int | None = None,
    object_type: str | None = None,
    object_id: str | int | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """在调用方的事务里写一条：要与别的写入同进同退时用（如导出计数，计数就是审计日志本身）。"""
    now = utcnow()
    s.add(
        AuditLog(
            log_month=month_start(biz_date(now)),
            occurred_at=now,
            action=action.value,
            user_id=actor.user_id,
            user_email=actor.email,
            workspace_id=workspace_id,
            object_type=object_type,
            object_id=None if object_id is None else str(object_id),
            detail=detail,
            ip=actor.ip,
            user_agent=actor.user_agent,
        )
    )


@dataclass(frozen=True)
class Filters:
    start: date  # 业务日（北京时间），含
    end: date
    action: str | None = None
    email: str | None = None  # 包含即可，不分大小写
    workspace_id: int | None = None


def query(f: Filters):
    """审计日志查询（「审计日志」页与导出共用）。按月分区：分区键也带上，只扫用到的月份。"""
    start = datetime.combine(f.start, time.min, tzinfo=BIZ_TZ)
    end = datetime.combine(f.end + timedelta(days=1), time.min, tzinfo=BIZ_TZ)
    q = select(AuditLog).where(
        AuditLog.log_month.between(month_start(f.start), month_start(f.end)),
        AuditLog.occurred_at >= start, AuditLog.occurred_at < end,
    )  # fmt: skip
    if f.action:
        q = q.where(AuditLog.action == f.action)
    if f.email:
        q = q.where(AuditLog.user_email.ilike(f"%{f.email.strip()}%"))
    if f.workspace_id is not None:
        q = q.where(AuditLog.workspace_id == f.workspace_id)
    return q


def search(f: Filters, offset: int, limit: int) -> tuple[int, list[AuditLog]]:
    with system_session() as s:
        q = query(f)
        total = s.scalar(select(func.count()).select_from(q.subquery())) or 0
        rows = list(s.scalars(q.order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc()).offset(offset).limit(limit)))
    return total, rows


def workspace_names(ids: set[int | None]) -> dict[int, str]:
    """审计记录里出现的客户名（客户删除后仍能按 id 查到名字）。"""
    ids = {i for i in ids if i}
    if not ids:
        return {}
    with system_session() as s:
        return dict(s.execute(select(Workspace.id, Workspace.name).where(Workspace.id.in_(ids))).all())


_seen_client_access: set[tuple[int, int, date]] = set()


def record_client_access(actor: Actor, workspace_id: int) -> None:
    if actor.user_id is None:
        return
    key = (actor.user_id, workspace_id, biz_date())
    if key in _seen_client_access:
        return
    record(Action.VIEW_CLIENT_DATA, actor, workspace_id=workspace_id)
    if len(_seen_client_access) > 50_000:  # 进程常驻，跨天后旧键无用，粗暴清空即可
        _seen_client_access.clear()
    _seen_client_access.add(key)
