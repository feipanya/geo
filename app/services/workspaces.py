"""客户与套餐（H-01、H-02，《管理端功能设计》§7.1）。仅 owner 经 /api/system/workspaces 调用。

状态机：试用 → 正式 → 暂停 → 已终止 → 已归档
- 暂停：停止检测、保留数据（欠费或阶段性停止）
- 已终止：停止一切，进入数据保留期（data_retain_days，从终止那一刻算起；M6 起到期前后持续提醒，不自动删除）
- 已归档：客户数据已删除（M6 第 3 批起只能由删除任务完成）；M6 之前手动改成已归档的客户，数据还在库里
调度只跑 trial / active 的客户（services/monitoring/scheduling.py），状态一改，下一次入队即生效；
已经提交的任务照常拉回结果，钱已经花了，数据不能丢。
"""

import re
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.timeutil import biz_date, month_start, utcnow
from app.db.models import Brand, DailyCostSummary, UserWorkspaceRole, Workspace, WorkspaceExport
from app.db.session import system_session
from app.services import audit
from app.services.audit import Actor

STATUSES = ("trial", "active", "suspended", "terminated", "archived")
TRANSITIONS: dict[str, frozenset[str]] = {
    "trial": frozenset({"active", "suspended", "terminated"}),
    "active": frozenset({"suspended", "terminated"}),
    "suspended": frozenset({"active", "terminated"}),
    "terminated": frozenset(),  # 已归档 = 数据已删除：只能由删除任务在零残留扫描通过后写入（M6，services/data_purge）
    "archived": frozenset(),
}
EDITABLE = (
    "name", "industry", "contact_name", "contact_email", "plan_name", "monthly_quota", "service_fee",
    "service_start", "service_end", "quota_action", "data_retain_days", "note",
)  # fmt: skip
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")


@dataclass(frozen=True)
class WorkspaceRow:
    ws: Workspace
    brand_count: int
    account_count: int
    month_calls: int
    month_cost: Decimal


def _check_period(start: date | None, end: date | None) -> None:
    if start and end and end < start:
        raise Unprocessable("服务期结束日期不能早于开始日期")


def list_workspaces(*, include_archived: bool = False, today: date | None = None) -> list[WorkspaceRow]:
    since = month_start(today or biz_date())
    with system_session() as s:
        q = select(Workspace).where(Workspace.deleted_at.is_(None)).order_by(Workspace.id)
        if not include_archived:
            q = q.where(Workspace.status != "archived")
        rows = list(s.scalars(q))
        ids = [w.id for w in rows]
        brands = dict(
            s.execute(
                select(Brand.workspace_id, func.count())
                .where(Brand.workspace_id.in_(ids), Brand.deleted_at.is_(None))
                .group_by(Brand.workspace_id)
            ).all()
        )
        accounts = dict(
            s.execute(
                select(UserWorkspaceRole.workspace_id, func.count(func.distinct(UserWorkspaceRole.user_id)))
                .where(UserWorkspaceRole.workspace_id.in_(ids))
                .group_by(UserWorkspaceRole.workspace_id)
            ).all()
        )
        usage = {
            ws: (int(calls or 0), Decimal(amount or 0))
            for ws, calls, amount in s.execute(
                select(
                    DailyCostSummary.workspace_id,
                    func.sum(DailyCostSummary.call_count).filter(DailyCostSummary.source == "geo_api"),
                    func.sum(DailyCostSummary.total_amount),
                )
                .where(DailyCostSummary.workspace_id.in_(ids), DailyCostSummary.stat_date >= since)
                .group_by(DailyCostSummary.workspace_id)
            )
        }
    return [
        WorkspaceRow(w, brands.get(w.id, 0), accounts.get(w.id, 0), *usage.get(w.id, (0, Decimal(0)))) for w in rows
    ]


def expiring(days: int, today: date | None = None) -> list[Workspace]:
    """服务期在 days 天内到期或已过期、仍在试用 / 正式中的客户（H-03），最早到期的在前。"""
    today = today or biz_date()
    with system_session() as s:
        rows = list(
            s.scalars(
                select(Workspace)
                .where(
                    Workspace.status.in_(("trial", "active")),
                    Workspace.deleted_at.is_(None),
                    Workspace.service_end.is_not(None),
                    Workspace.service_end <= today + timedelta(days=days),
                )
                .order_by(Workspace.service_end, Workspace.id)
            )
        )
        s.expunge_all()
        return rows


RETAINING = ("terminated", "archived")  # 已终止，或 M6 之前手动归档、数据其实还在的


def retain_until(ws: Workspace) -> date | None:
    """数据保留期截止日（H-04）：终止时间的北京日期 + 保留天数。数据已删除或还没终止的为 None。"""
    if ws.status not in RETAINING or ws.terminated_at is None or ws.data_deleted_at is not None:
        return None
    return biz_date(ws.terminated_at) + timedelta(days=ws.data_retain_days)


@dataclass(frozen=True)
class Retention:
    ws: Workspace
    retain_until: date
    days_left: int  # 负数 = 已过截止日
    latest_export: WorkspaceExport | None


def retention(today: date | None = None) -> list[Retention]:
    """数据保留期内（或已过、还没删）的客户与各自最近一次导出，截止日早的在前（H-04）。"""
    today = today or biz_date()
    with system_session() as s:
        rows = list(s.scalars(
            select(Workspace).where(Workspace.status.in_(RETAINING), Workspace.deleted_at.is_(None),
                                    Workspace.data_deleted_at.is_(None), Workspace.terminated_at.is_not(None))
        ))  # fmt: skip
        latest = {
            e.workspace_id: e
            for e in s.scalars(
                select(WorkspaceExport)
                .where(WorkspaceExport.workspace_id.in_([w.id for w in rows]))
                .order_by(WorkspaceExport.workspace_id, WorkspaceExport.id.desc())
                .distinct(WorkspaceExport.workspace_id)
            )
        }
        s.expunge_all()
    out = []
    for ws in rows:
        until = retain_until(ws)
        if until is not None:
            out.append(Retention(ws, until, (until - today).days, latest.get(ws.id)))
    return sorted(out, key=lambda r: (r.retain_until, r.ws.id))


def get_workspace(workspace_id: int) -> Workspace:
    with system_session() as s:
        ws = s.get(Workspace, workspace_id)
        if ws is None or ws.deleted_at is not None:
            raise NotFound()
        return ws


def create_workspace(fields: dict[str, Any], actor: Actor) -> Workspace:
    """单页表单（MVP 代替四步向导）：基本信息 + 套餐与配额 + 服务费 + 服务期。品牌与客户账号在后续页面添加。"""
    slug = fields.pop("slug", None) or f"ws-{secrets.token_hex(4)}"
    if not _SLUG.match(slug):
        raise Unprocessable("slug 只能用小写字母、数字和连字符，2–40 位")
    _check_period(fields.get("service_start"), fields.get("service_end"))
    with system_session() as s, s.begin():
        if s.scalar(select(Workspace.id).where(Workspace.slug == slug)) is not None:
            raise Conflict("slug 已被使用")
        ws = Workspace(slug=slug, **{k: v for k, v in fields.items() if k in EDITABLE})
        s.add(ws)
        s.flush()
        s.refresh(ws)
    audit.record(
        audit.Action.CONFIG_CHANGE, actor, workspace_id=ws.id, object_type="workspace", object_id=ws.id,
        detail={"created": _snapshot(ws)},
    )  # fmt: skip
    return ws


def update_workspace(workspace_id: int, changes: dict[str, Any], actor: Actor) -> Workspace:
    with system_session() as s, s.begin():
        ws = s.get(Workspace, workspace_id, with_for_update=True)
        if ws is None or ws.deleted_at is not None:
            raise NotFound()
        if ws.data_deleted_at is not None:
            raise Conflict("这个客户的数据已删除，客户记录留作合同记录、不能再改", code="DATA_DELETED")
        diff = {}
        for key, value in changes.items():
            if key in EDITABLE and getattr(ws, key) != value:
                diff[key] = [_jsonable(getattr(ws, key)), _jsonable(value)]
                setattr(ws, key, value)
        _check_period(ws.service_start, ws.service_end)
        if diff:
            ws.updated_at = utcnow()
    if diff:  # 套餐、配额、服务费变更必须留痕（《管理端功能设计》§7.9）
        audit.record(
            audit.Action.CONFIG_CHANGE, actor, workspace_id=workspace_id, object_type="workspace",
            object_id=workspace_id, detail=diff,
        )  # fmt: skip
    return ws


def change_status(workspace_id: int, target: str, actor: Actor, reason: str | None = None) -> Workspace:
    if target not in STATUSES:
        raise Unprocessable(f"未知状态：{target}")
    with system_session() as s, s.begin():
        ws = s.get(Workspace, workspace_id, with_for_update=True)
        if ws is None or ws.deleted_at is not None:
            raise NotFound()
        current = ws.status
        if target not in TRANSITIONS[current]:
            raise Conflict(
                f"不能从「{current}」改为「{target}」",
                detail={"from": current, "allowed": sorted(TRANSITIONS[current])},
            )
        ws.status, ws.updated_at = target, utcnow()
        if target == "terminated":
            ws.terminated_at = ws.updated_at  # 数据保留期从这一刻算起（H-04）；已终止只能走向已归档，之后不再变
    audit.record(
        audit.Action.CONFIG_CHANGE, actor, workspace_id=workspace_id, object_type="workspace",
        object_id=workspace_id, detail={"status": [current, target], "reason": reason},
    )  # fmt: skip
    return ws


def _jsonable(v: Any) -> Any:
    return str(v) if isinstance(v, Decimal | date) else v


def _snapshot(ws: Workspace) -> dict[str, Any]:
    return {k: _jsonable(getattr(ws, k)) for k in ("slug", "status", *EDITABLE)}
