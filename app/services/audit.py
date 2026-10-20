"""审计日志（A-11）：append-only，用独立事务写入。

独立事务的原因：登录失败、权限被拒这类事件发生时，主事务往往要回滚，审计记录不能跟着丢。
客户数据访问（view_client_data）按「用户 × 客户 × 天」去重，否则每个请求都写一条。
"""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any

from app.core.logging import get_logger
from app.core.timeutil import biz_date, month_start, utcnow
from app.db.models import AuditLog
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
    now = utcnow()
    with system_session() as s, s.begin():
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
