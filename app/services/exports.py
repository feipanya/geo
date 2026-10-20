"""导出限流与审计（G-05，《开发执行方案》§6 M5 口径 7）。

- 只管服务端产出的文件：报告 PPTX 下载（管理端与客户端）、文章 Word 导出、审计日志导出
- owner 不限；其余内部账号按 operator 额度，客户账号按 client 额度，每个业务日（北京时间）计
- 计数就是审计日志：当天 action = export 的条数。检查与写审计在同一个事务里、按账号加事务级咨询锁，
  并发的两次导出不会一起越过上限。先计数后产出文件，超限 429 不白生成
"""

from datetime import datetime, time

from sqlalchemy import func, select, text

from app.core.errors import TooManyRequests
from app.core.timeutil import BIZ_TZ, biz_date, month_start
from app.db.models import AuditLog
from app.db.session import system_session
from app.services import audit, settings_store
from app.services.audit import Action, Actor

KEY = "export_limits"
DEFAULT = {"operator": 50, "client": 20}
_LOCK_NS = 0x45585054  # 'EXPT'：咨询锁的命名空间，与别的咨询锁区分开


def limits() -> dict[str, int]:
    value = settings_store.get(KEY) or {}
    return {k: int(value.get(k, v)) for k, v in DEFAULT.items()}


def set_limits(actor: Actor, *, operator: int, client: int) -> dict[str, int]:
    value = {"operator": operator, "client": client}
    settings_store.put(KEY, value, "每个账号每个业务日的导出次数上限（G-05）；owner 不限")
    audit.record(Action.CONFIG_CHANGE, actor, object_type="export_limits", object_id="global", detail=value)
    return value


def quota_of(user_type: str, is_owner: bool) -> int | None:
    """None = 不限。"""
    if is_owner:
        return None
    return limits()["client" if user_type == "client" else "operator"]


def used_today(s, user_id: int) -> int:
    today = biz_date()
    start = datetime.combine(today, time.min, tzinfo=BIZ_TZ)
    return s.scalar(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.log_month == month_start(today), AuditLog.user_id == user_id,
            AuditLog.action == Action.EXPORT.value, AuditLog.occurred_at >= start,
        )
    ) or 0  # fmt: skip


def consume(
    actor: Actor, *, user_type: str, is_owner: bool, kind: str, workspace_id: int | None = None,
    object_type: str | None = None, object_id: str | int | None = None, detail: dict | None = None,
) -> None:  # fmt: skip
    """记一次导出；超限时 429 EXPORT_LIMIT，不写审计（没有导出）。kind：report_pptx / article_docx / audit_csv。"""
    quota = quota_of(user_type, is_owner)
    with system_session() as s, s.begin():
        if quota is not None:
            s.execute(text("SELECT pg_advisory_xact_lock(:ns, :uid)"), {"ns": _LOCK_NS, "uid": actor.user_id % 2**31})
            used = used_today(s, actor.user_id)
            if used >= quota:
                raise TooManyRequests(f"今天的导出次数已用完（每天 {quota} 次），明天再来；如确有需要请联系服务方",
                                      code="EXPORT_LIMIT")  # fmt: skip
        audit.add(s, Action.EXPORT, actor, workspace_id=workspace_id, object_type=object_type, object_id=object_id,
                  detail={"kind": kind, **(detail or {})})  # fmt: skip
