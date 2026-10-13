"""管理端 · 总览（D-01，《API 接口规范》§3）与客户切换器用的可访问客户列表。

只给内部人员：客户账号走 /api/client/*（M5），这里一律 403。
跨客户接口没有路径上的 workspace_id，可见范围由当前用户的角色推出（owner 全部，其余按授权）。
"""

from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from app.api.admin.monitoring import (
    AvgRankOut,
    RateCompare,
    RateOut,
    SampleOut,
    WindowOut,
    rate_compare,
    rate_out,
    sample_out,
)
from app.api.deps import CurrentUserDep, client_meta
from app.core.errors import Forbidden
from app.core.money import to_api_str
from app.services import metrics, overview
from app.services.audit import record_client_access
from app.services.auth import CurrentUser
from app.services.permissions import Perm, allowed

router = APIRouter(prefix="/api/admin", tags=["overview"])


def require_internal(user: CurrentUserDep) -> CurrentUser:
    if user.user_type != "internal":
        raise Forbidden()
    return user


InternalUser = Annotated[CurrentUser, Depends(require_internal)]


def _scope(user: CurrentUser) -> set[int] | None:
    return None if user.is_owner else set(user.workspace_roles)


def _can_view_cost(user: CurrentUser, workspace_id: int) -> bool:
    return allowed(set(user.roles_in(workspace_id)), Perm.VIEW_COST)


# ---- 客户切换器 -----------------------------------------------------------------


class BrandBrief(BaseModel):
    id: int
    name: str


class WorkspaceBrief(BaseModel):
    id: int
    name: str
    status: str
    roles: list[str]
    can_view_cost: bool
    brands: list[BrandBrief]


@router.get("/workspaces")
def my_workspaces(user: InternalUser) -> list[WorkspaceBrief]:
    """全局条的客户切换器：当前用户能访问的客户及其品牌。"""
    out = []
    for ws, brands in overview.workspaces_with_brands(_scope(user)):
        out.append(WorkspaceBrief(
            id=ws.id, name=ws.name, status=ws.status, roles=sorted(user.roles_in(ws.id)),
            can_view_cost=_can_view_cost(user, ws.id), brands=[BrandBrief(id=b, name=n) for b, n in brands],
        ))  # fmt: skip
    return out


# ---- D-01 跨客户总览 ------------------------------------------------------------


class OverviewRow(BaseModel):
    workspace_id: int
    workspace_name: str
    workspace_status: str
    brand_id: int
    brand_name: str
    health: str  # green / yellow / red
    health_reasons: list[str]
    latest_run_date: date | None
    sample: SampleOut
    mention_rate: RateCompare
    avg_rank: AvgRankOut
    top1_rate: RateOut
    top3_rate: RateOut
    top10_rate: RateOut
    sentiment: dict[str, RateOut]
    negative_alert: bool
    month_calls: int
    monthly_quota: int | None
    month_cost: str | None  # 无成本权限时为 null
    todo_count: int


class AnomalyOut(BaseModel):
    workspace_id: int
    workspace_name: str
    brand_id: int
    brand_name: str
    question_id: int
    question: str
    mention_rate: RateCompare


class TodoOut(BaseModel):
    workspace_id: int
    workspace_name: str
    kind: str
    count: int
    detail: str


class CostShare(BaseModel):
    workspace_id: int
    workspace_name: str
    amount: str
    share: float | None
    service_fee: str | None
    cost_to_fee: float | None  # 监测成本 / 服务费：识别亏钱客户


class CostOverview(BaseModel):
    month_total: str
    projected_month_total: str
    by_workspace: list[CostShare]


class CrossWorkspaceOut(BaseModel):
    window: WindowOut
    rows: list[OverviewRow]
    anomalies: list[AnomalyOut]
    todos: list[TodoOut]
    cost: CostOverview | None  # 只给 owner（VIEW_COST）
    thresholds: dict


@router.get("/overview/cross-workspace")
def cross_workspace(
    user: InternalUser,
    request: Request,
    end: date | None = None,
    days: int = Query(default=7, ge=1, le=30),
) -> CrossWorkspaceOut:
    """各客户近 N 日指标 + 显著性环比 + 配额 + 待办 + 异动 + 成本，一次请求拿全（I-01）。"""
    data = overview.build(_scope(user), days=days, end=end)
    ip, ua = client_meta(request)
    for ws_id in {r.workspace.id for r in data.rows}:
        record_client_access(user.actor(ip, ua), ws_id)  # 看了哪些客户的数据要留痕（A-11）
    th = metrics.thresholds()
    rows = []
    for r in data.rows:
        cur, prev = r.current, r.previous
        neg_x, neg_n = cur.rate("negative_rate")
        rows.append(OverviewRow(
            workspace_id=r.workspace.id, workspace_name=r.workspace.name, workspace_status=r.workspace.status,
            brand_id=r.brand_id, brand_name=r.brand_name, health=r.health, health_reasons=r.health_reasons,
            latest_run_date=r.latest_run_date, sample=sample_out(cur),
            mention_rate=rate_compare(cur, prev, "mention_rate", th),
            avg_rank=AvgRankOut(value=cur.avg_rank, n=cur.mentioned, previous=prev.avg_rank, previous_n=prev.mentioned),
            top1_rate=rate_out(cur, "top1_rate"), top3_rate=rate_out(cur, "top3_rate"),
            top10_rate=rate_out(cur, "top10_rate"),
            sentiment={k: RateOut(value=metrics.ratio(cur.sentiment[k], cur.mentioned), x=cur.sentiment[k],
                                  n=cur.mentioned) for k in metrics.SENTIMENTS},
            negative_alert=bool(neg_n) and neg_x / neg_n > overview.negative_rate_limit(r.workspace.id),
            month_calls=r.month_calls, monthly_quota=r.workspace.monthly_quota,
            month_cost=to_api_str(r.month_cost) if _can_view_cost(user, r.workspace.id) else None,
            todo_count=r.todo_count,
        ))  # fmt: skip
    anomalies = [
        AnomalyOut(
            workspace_id=a.workspace_id, workspace_name=a.workspace_name, brand_id=a.brand_id, brand_name=a.brand_name,
            question_id=a.question_id, question=a.question,
            mention_rate=RateCompare(
                value=metrics.ratio(*a.current), x=a.current[0], n=a.current[1],
                previous=RateOut(value=metrics.ratio(*a.previous), x=a.previous[0], n=a.previous[1]),
                change_pp=a.change.change_pp, z=a.change.z, significant=a.change.significant,
                direction=a.change.direction, reason=a.change.reason,
            ),
        )
        for a in data.anomalies
    ]  # fmt: skip
    cost = None
    if user.is_owner:
        total = data.month_total
        cost = CostOverview(
            month_total=to_api_str(total), projected_month_total=to_api_str(data.projected_month_total),
            by_workspace=[
                CostShare(
                    workspace_id=w.id, workspace_name=w.name, amount=to_api_str(amount),
                    share=round(float(amount / total), 4) if total else None,
                    service_fee=None if w.service_fee is None else str(w.service_fee),
                    cost_to_fee=round(float(amount / w.service_fee), 4) if w.service_fee else None,
                )
                for w, amount in data.cost_by_workspace
            ],
        )  # fmt: skip
    return CrossWorkspaceOut(
        window=WindowOut(start=data.window_end - timedelta(days=days - 1), end=data.window_end),
        rows=rows,
        anomalies=anomalies,
        todos=[TodoOut(**t.__dict__) for t in data.todos],
        cost=cost,
        thresholds=th,
    )


# ---- 全局条 --------------------------------------------------------------------


class AlertOut(BaseModel):
    id: int
    level: str
    title: str
    message: str | None
    workspace_id: int | None
    triggered_at: datetime


class StatusBarOut(BaseModel):
    today: date
    planned: int  # 今日计划子任务数
    fetched: int  # 已拿到结果
    failed: int
    balance: dict | None  # owner：最近一次余额检查（金额为字符串）
    submission_paused: dict | None  # owner：提交暂停时的原因
    alerts: list[AlertOut]  # 近 24 小时告警，非 owner 只看授权客户的


@router.get("/status-bar")
def status_bar(user: InternalUser) -> StatusBarOut:
    """全局条一次拿全：今日任务进度 · API 余额 · 告警铃铛（《管理端功能设计》§1）。"""
    bar = overview.status_bar(_scope(user), is_owner=user.is_owner)
    return StatusBarOut(
        today=bar.today, planned=bar.planned, fetched=bar.fetched, failed=bar.failed, balance=bar.balance,
        submission_paused=bar.submission_paused,
        alerts=[AlertOut(id=a.id, level=a.level, title=a.title, message=a.message, workspace_id=a.workspace_id,
                         triggered_at=a.triggered_at) for a in bar.alerts],
    )  # fmt: skip


# ---- 数据字典 ------------------------------------------------------------------


class PlatformOut(BaseModel):
    code: str
    name: str
    is_mobile: bool
    supports_reasoning: bool


@router.get("/dicts/platforms")
def platforms(_user: InternalUser) -> list[PlatformOut]:
    """监测配置页的平台选项（已启用的平台，按排序）。"""
    return [
        PlatformOut(code=p.code, name=p.name, is_mobile=p.is_mobile, supports_reasoning=p.supports_reasoning)
        for p in overview.enabled_platforms()
    ]
