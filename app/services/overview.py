"""跨客户总览（D-01，《管理端功能设计》§2.1）：每天第一眼看的页面，后端算好，前端只渲染。

- 每个客户 × 品牌一行：近 7 日指标（带样本量与显著性环比）、本月用量与配额、待办数、健康状态
- 今日异动：只从「显著变化」里挑变化最大的 客户 × 问题（《技术方案》§9.3），样本不足的不上榜
- 成本概览只给有成本权限的人（operator 看不到钱，《管理端功能设计》§7.2）

客户数据一律经 workspace_session 读（RLS 生效），客户清单与成本汇总这类跨客户的元数据走 system_session。
"""

import calendar
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.core.timeutil import biz_date, month_start, utcnow
from app.db.models import (
    AlertLog,
    Article,
    Brand,
    DailyCostSummary,
    PlatformDict,
    ProviderSubtask,
    ProviderTask,
    PublishPlan,
    Question,
    Workspace,
)
from app.db.session import system_session, workspace_session
from app.services import alerts, metrics, settings_store
from app.services.metrics import Counts, Filters

OVERVIEW_STATUSES = ("trial", "active", "suspended")
DEFAULT_NEGATIVE_RATE = 0.2  # 负面率超过它标红；可在 alert_rule.negative_spike.threshold.max_rate 覆盖
DATA_GAP_DAYS = 2  # 正常运行的客户超过这么多天没有新数据 = 数据断档
EXPIRING_DAYS = 30
PARALLEL_WORKSPACES = 4  # 跨客户总览并行算的客户数，小于 API 每个进程的连接池


@dataclass
class BrandRow:
    workspace: Workspace
    brand_id: int
    brand_name: str
    latest_run_date: date | None
    current: Counts
    previous: Counts
    month_calls: int
    month_cost: Decimal
    todo_count: int
    health: str = "green"
    health_reasons: list[str] = field(default_factory=list)


@dataclass
class Anomaly:
    workspace_id: int
    workspace_name: str
    brand_id: int
    brand_name: str
    question_id: int
    question: str
    current: tuple[int, int]
    previous: tuple[int, int]
    change: metrics.Change


@dataclass
class Todo:
    workspace_id: int
    workspace_name: str
    kind: str  # failed_tasks / overdue_tasks / service_expiring / pending_review / to_schedule / publish_overdue
    count: int
    detail: str


@dataclass
class Overview:
    window_end: date
    days: int
    rows: list[BrandRow]
    anomalies: list[Anomaly]
    todos: list[Todo]
    month_total: Decimal
    projected_month_total: Decimal
    cost_by_workspace: list[tuple[Workspace, Decimal]]


def accessible_workspaces(workspace_ids: set[int] | None) -> list[Workspace]:
    """workspace_ids 为 None 表示 owner（全部客户）。已终止与已归档的客户不进日常总览。"""
    with system_session() as s:
        q = (
            select(Workspace)
            .where(Workspace.deleted_at.is_(None), Workspace.status.in_(OVERVIEW_STATUSES))
            .order_by(Workspace.id)
        )
        if workspace_ids is not None:
            q = q.where(Workspace.id.in_(workspace_ids or {0}))
        return list(s.scalars(q))


def workspaces_with_brands(workspace_ids: set[int] | None) -> list[tuple[Workspace, list[tuple[int, str]]]]:
    out = []
    for ws in accessible_workspaces(workspace_ids):
        with workspace_session(ws.id) as s, s.begin():
            brands = s.execute(select(Brand.id, Brand.name).where(Brand.deleted_at.is_(None)).order_by(Brand.id)).all()
        out.append((ws, [(b, n) for b, n in brands]))
    return out


def _month_usage(ids: list[int], today: date) -> dict[int, tuple[int, Decimal]]:
    with system_session() as s:
        rows = s.execute(
            select(
                DailyCostSummary.workspace_id,
                func.sum(DailyCostSummary.call_count).filter(DailyCostSummary.source == "geo_api"),
                func.sum(DailyCostSummary.total_amount),
            )
            .where(DailyCostSummary.workspace_id.in_(ids or [0]), DailyCostSummary.stat_date >= month_start(today))
            .group_by(DailyCostSummary.workspace_id)
        ).all()
    return {ws: (int(calls or 0), Decimal(amount or 0)) for ws, calls, amount in rows}


def build(workspace_ids: set[int] | None, *, days: int = 7, end: date | None = None) -> Overview:
    today = biz_date()
    end = end or today
    workspaces = accessible_workspaces(workspace_ids)
    usage = _month_usage([w.id for w in workspaces], today)
    th = metrics.thresholds()
    rows: list[BrandRow] = []
    anomalies: list[Anomaly] = []
    todos: list[Todo] = []
    # 各客户互不相关、各用各的会话：并行算，耗时不再随客户数线性增长（M7 第 5 批压测：15 个客户、近 30 天 1.8 秒）。
    # 线程数小于 API 每个进程的连接池（5），不挤占别的请求
    with ThreadPoolExecutor(max_workers=PARALLEL_WORKSPACES) as pool:
        parts = pool.map(lambda ws: _workspace_part(ws, usage.get(ws.id, (0, Decimal(0))), th, today, end, days),
                         workspaces)  # fmt: skip
        for ws_rows, ws_anomalies, ws_todos in parts:
            rows += ws_rows
            anomalies += ws_anomalies
            todos += ws_todos
    anomalies.sort(key=lambda a: -abs(a.change.change_pp or 0))
    month_total = sum((c for _, c in usage.values()), Decimal(0))
    elapsed = (today - month_start(today)).days + 1
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    projected = (month_total / elapsed * days_in_month).quantize(Decimal("0.0001")) if elapsed else month_total
    return Overview(
        window_end=end, days=days, rows=rows, anomalies=anomalies[:5], todos=todos, month_total=month_total,
        projected_month_total=projected,
        cost_by_workspace=sorted(((w, usage.get(w.id, (0, Decimal(0)))[1]) for w in workspaces), key=lambda x: -x[1]),
    )  # fmt: skip


def _assess_health(row: BrandRow, th: dict, today: date) -> None:
    """绿 = 正常；黄 = 配额告警 / 数据不完整；红 = 数据断档 / 提及率显著下滑 / 负面率超阈值。"""
    ws, reasons = row.workspace, row.health_reasons
    red = yellow = False
    if ws.status in ("trial", "active") and (
        row.latest_run_date is None or (today - row.latest_run_date).days > DATA_GAP_DAYS
    ):
        red = True
        reasons.append("数据断档：最近没有新的检测结果")
    x1, n1 = row.current.rate("mention_rate")
    x2, n2 = row.previous.rate("mention_rate")
    if metrics.compare(x1, n1, x2, n2, th).direction == "down":
        red = True
        reasons.append("提及率显著下滑")
    neg_x, neg_n = row.current.rate("negative_rate")
    if neg_n and neg_x / neg_n > negative_rate_limit(ws.id):
        red = True
        reasons.append("负面率超过阈值")
    if ws.monthly_quota and row.month_calls >= ws.monthly_quota * 0.8:
        yellow = True
        reasons.append(f"本月配额已用 {row.month_calls}/{ws.monthly_quota}")
    if row.current.incomplete:
        yellow = True
        reasons.append("近期数据不完整（完成率 < 90%）")
    row.health = "red" if red else "yellow" if yellow else "green"


def negative_rate_limit(workspace_id: int | None = None) -> float:
    return float(alerts.threshold("negative_spike", workspace_id).get("max_rate", DEFAULT_NEGATIVE_RATE))


def _workspace_part(
    ws: Workspace, usage: tuple[int, Decimal], th: dict, today: date, end: date, days: int
) -> tuple[list[BrandRow], list[Anomaly], list[Todo]]:
    calls, cost = usage
    ws_todos = _todos(ws, today)
    rows, anomalies = [], []
    with workspace_session(ws.id) as s, s.begin():
        brands = s.execute(
            select(Brand.id, Brand.name).where(Brand.deleted_at.is_(None), Brand.is_active).order_by(Brand.id)
        ).all()
        for brand_id, brand_name in brands:
            f = Filters(brand_id, end - timedelta(days=days - 1), end)
            cur_q, prev_q = _by_question(s, f)
            row = BrandRow(
                workspace=ws, brand_id=brand_id, brand_name=brand_name,
                latest_run_date=metrics.latest_run_date(s, brand_id), current=_sum(cur_q), previous=_sum(prev_q),
                month_calls=calls, month_cost=cost, todo_count=sum(t.count for t in ws_todos),
            )  # fmt: skip
            _assess_health(row, th, today)
            rows.append(row)
            anomalies.extend(_question_anomalies(s, ws, brand_id, brand_name, cur_q, prev_q, th))
    return rows, anomalies, ws_todos


def _by_question(s, f: Filters) -> tuple[dict[tuple, Counts], dict[tuple, Counts]]:
    """本期与上期（紧挨着的前一段同样长的时间）按问题的计数：一次查询按「问题 × 日期」取，再按日期分到两期。

    以前每个品牌分别查本期合计、上期合计、本期按问题、上期按问题，15 个客户时跨客户总览要 3 秒以上（M7 第 5 批压测）；
    计数都可以相加，合计由按问题的计数求和得到，结果不变。
    """
    prev_f = f.shifted(f.days)
    both = Filters(f.brand_id, prev_f.start, f.end, f.tiers, f.platforms, f.question_id)
    cur: dict[tuple, Counts] = {}
    prev: dict[tuple, Counts] = {}
    for (question_id, run_date), counts in metrics.aggregate(s, both, ["question_id", "run_date"]).items():
        bucket = cur if run_date >= f.start else prev
        bucket.setdefault((question_id,), Counts()).__iadd__(counts)
    return cur, prev


def _sum(by_question: dict[tuple, Counts]) -> Counts:
    total = Counts()
    for counts in by_question.values():
        total += counts
    return total


def _question_anomalies(s, ws: Workspace, brand_id: int, brand_name: str, cur: dict, prev: dict, th: dict):
    out = []
    for key, c in cur.items():
        p = prev.get(key)
        if p is None:
            continue
        x1, n1 = c.rate("mention_rate")
        x2, n2 = p.rate("mention_rate")
        change = metrics.compare(x1, n1, x2, n2, th)
        if change.significant:
            out.append((key[0], (x1, n1), (x2, n2), change))
    if not out:
        return []
    texts = dict(s.execute(select(Question.id, Question.text).where(Question.id.in_([q for q, *_ in out]))).all())
    return [
        Anomaly(ws.id, ws.name, brand_id, brand_name, qid, texts.get(qid, ""), cur_xn, prev_xn, change)
        for qid, cur_xn, prev_xn, change in out
    ]


def _todos(ws: Workspace, today: date) -> list[Todo]:
    out = []
    with workspace_session(ws.id) as s, s.begin():
        failed = s.scalar(
            select(func.count())
            .select_from(ProviderTask)
            .where(
                ProviderTask.workspace_id == ws.id,  # 显式带上客户：RLS 的 OR 策略用不上 workspace_id 开头的索引
                ProviderTask.run_date >= today - timedelta(days=7),
                ProviderTask.status.in_(("failed", "dead", "partial_completed")),
            )
        )
        overdue = s.scalar(
            select(func.count())
            .select_from(ProviderTask)
            .where(
                ProviderTask.workspace_id == ws.id,
                ProviderTask.status.in_(("submitted", "processing", "timeout")),
                ProviderTask.timeout_at < utcnow(),
            )
        )
        # M4 内容闭环：待审核、审核通过还没排期、过点 24 小时还没回填链接（回填即进引用追踪，漏了闭环就断）
        live = (Article.workspace_id == ws.id) & Article.deleted_at.is_(None)
        reviewing = s.scalar(select(func.count()).where(live, Article.status == "pending_review"))
        to_schedule = s.scalar(select(func.count()).where(live, Article.status == "approved"))
        unfilled = s.scalar(
            select(func.count())
            .select_from(PublishPlan)
            .where(
                PublishPlan.workspace_id == ws.id,
                PublishPlan.status == "scheduled",
                PublishPlan.scheduled_at <= utcnow() - timedelta(hours=24),
            )
        )
    if failed:
        out.append(Todo(ws.id, ws.name, "failed_tasks", failed, "近 7 天有任务失败或部分失败，用 retry-task 处理"))
    if overdue:
        out.append(Todo(ws.id, ws.name, "overdue_tasks", overdue, "有任务超时未完成，排查见《运维手册》§3.1"))
    if reviewing:
        out.append(Todo(ws.id, ws.name, "pending_review", reviewing, "有文章等待审核，在「审核」页处理"))
    if to_schedule:
        out.append(Todo(ws.id, ws.name, "to_schedule", to_schedule, "审核通过的文章还没排期，在「发布排期」页安排"))
    if unfilled:
        out.append(Todo(ws.id, ws.name, "publish_overdue", unfilled, "排期过点 24 小时还没回填链接，回填才进引用追踪"))
    if ws.service_end and ws.status in ("trial", "active") and (ws.service_end - today).days <= EXPIRING_DAYS:
        left = (ws.service_end - today).days
        out.append(Todo(ws.id, ws.name, "service_expiring", 1, f"服务期还剩 {left} 天" if left >= 0 else "服务期已过"))
    return out


# ---- 全局条（每页常驻）：今日任务进度 · API 余额 · 告警铃铛 ---------------------------


@dataclass
class StatusBar:
    today: date
    planned: int
    fetched: int
    failed: int
    balance: dict | None  # 只给 owner：{"amount", "daily_spend", "runway_days", "checked_at"}
    submission_paused: dict | None
    alerts: list[AlertLog]


def status_bar(workspace_ids: set[int] | None, *, is_owner: bool, alert_limit: int = 10) -> StatusBar:
    today = biz_date()
    with system_session() as s:
        q = (
            select(
                func.count(),
                func.count().filter(ProviderSubtask.fetched_at.is_not(None)),
                func.count().filter(ProviderSubtask.status == "failed"),
            )
            .select_from(ProviderSubtask)
            .join(ProviderTask, ProviderTask.id == ProviderSubtask.provider_task_id)
            .where(ProviderTask.run_date == today)
        )
        alerts_q = select(AlertLog).where(AlertLog.triggered_at > utcnow() - timedelta(days=1))
        if workspace_ids is not None:
            q = q.where(ProviderTask.workspace_id.in_(workspace_ids or {0}))
            alerts_q = alerts_q.where(AlertLog.workspace_id.in_(workspace_ids or {0}))
        planned, fetched, failed = s.execute(q).one()
        alerts = list(s.scalars(alerts_q.order_by(AlertLog.triggered_at.desc()).limit(alert_limit)))
    return StatusBar(
        today=today, planned=planned, fetched=fetched, failed=failed,
        balance=settings_store.get(settings_store.PROVIDER_BALANCE) if is_owner else None,
        submission_paused=settings_store.get(settings_store.SUBMISSION_PAUSED) if is_owner else None,
        alerts=alerts,
    )  # fmt: skip


def enabled_platforms() -> list[PlatformDict]:
    with system_session() as s:
        return list(s.scalars(select(PlatformDict).where(PlatformDict.is_enabled).order_by(PlatformDict.sort_order)))
