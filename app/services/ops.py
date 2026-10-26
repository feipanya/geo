"""任务与队列监控（H-07 – H-09，《管理端功能设计》§7.7）：今日概况、失败任务与重试、pending 超时、手动入队、队列积压。

没有手动重试和手动触发，每次出问题都得 SSH 上服务器敲命令；这里是 CLI 的 retry-task / enqueue --manual 的界面版，
逻辑与 CLI 共用（polling.retry_task、scheduling.enqueue），投递由调用方（API / CLI）交给 Celery。
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import redis
from sqlalchemy import func, or_, select

from app.config import get_settings
from app.core.timeutil import biz_date, utcnow
from app.db.models import AsyncJob, Brand, ProviderSubtask, ProviderTask, Workspace
from app.db.session import system_session
from app.services import audit, settings_store
from app.services.audit import Actor
from app.services.monitoring import polling, scheduling

FINAL = ("completed", "partial_completed", "failed", "dead")
FAILED = ("failed", "dead", "partial_completed")
CELERY_QUEUE = "celery"  # Celery 默认队列在 Redis 里是同名列表


@dataclass
class TaskRow:
    id: int
    workspace_id: int
    workspace_name: str
    brand_id: int
    brand_name: str
    consumer_task_id: str
    run_date: date
    tier: str
    status: str
    subtask_count: int | None
    failed_subtasks: int
    submitted_at: datetime | None
    completed_at: datetime | None
    timeout_at: datetime | None
    last_polled_at: datetime | None
    retry_count: int
    error_code: str | None
    error_message: str | None
    actual_cost: Decimal | None


def _rows(where: list, limit: int) -> list[TaskRow]:
    failed_subs = (
        select(ProviderSubtask.provider_task_id, func.count().label("n"))
        .where(ProviderSubtask.status == "failed")
        .group_by(ProviderSubtask.provider_task_id)
        .subquery()
    )
    with system_session() as s:
        rows = s.execute(
            select(ProviderTask, Workspace.name, Brand.name, func.coalesce(failed_subs.c.n, 0))
            .join(Workspace, Workspace.id == ProviderTask.workspace_id)
            .join(Brand, Brand.id == ProviderTask.brand_id)
            .outerjoin(failed_subs, failed_subs.c.provider_task_id == ProviderTask.id)
            .where(*where)
            .order_by(ProviderTask.run_date.desc(), ProviderTask.id.desc())
            .limit(limit)
        ).all()
    return [
        TaskRow(
            id=t.id, workspace_id=t.workspace_id, workspace_name=ws_name, brand_id=t.brand_id, brand_name=brand_name,
            consumer_task_id=t.consumer_task_id, run_date=t.run_date, tier=t.tier, status=t.status,
            subtask_count=t.subtask_count, failed_subtasks=failed, submitted_at=t.submitted_at,
            completed_at=t.completed_at, timeout_at=t.timeout_at, last_polled_at=t.last_polled_at,
            retry_count=t.retry_count, error_code=t.error_code, error_message=t.error_message,
            actual_cost=t.actual_cost,
        )
        for t, ws_name, brand_name, failed in rows
    ]  # fmt: skip


def failed_tasks(days: int = 7, limit: int = 200) -> list[TaskRow]:
    since = biz_date() - timedelta(days=days)
    return _rows([ProviderTask.status.in_(FAILED), ProviderTask.run_date >= since], limit)


def pending_timeout(limit: int = 200) -> list[TaskRow]:
    """超过 timeout_at 仍未到终态的任务：跨境回调丢失或供应商处理变慢的直接信号。"""
    now = utcnow()
    return _rows(
        [ProviderTask.status.in_(polling.POLLABLE),
         or_(ProviderTask.timeout_at < now, ProviderTask.status == "timeout")], limit,
    )  # fmt: skip


@dataclass
class Breakdown:
    workspace_id: int
    workspace_name: str
    platform_code: str
    counts: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # 子任务状态 → 数量


@dataclass
class DaySummary:
    run_date: date
    tasks: dict[str, int]  # 任务状态 → 数量
    subtasks: dict[str, int]
    breakdown: list[Breakdown]


def day_summary(run_date: date) -> DaySummary:
    """某天的执行概况：任务与子任务按状态计数，子任务按客户 × 平台拆分。"""
    with system_session() as s:
        tasks = dict(
            s.execute(
                select(ProviderTask.status, func.count())
                .where(ProviderTask.run_date == run_date)
                .group_by(ProviderTask.status)
            ).all()
        )
        rows = s.execute(
            select(ProviderTask.workspace_id, Workspace.name, ProviderSubtask.platform_code, ProviderSubtask.status,
                   func.count())
            .join(ProviderTask, ProviderTask.id == ProviderSubtask.provider_task_id)
            .join(Workspace, Workspace.id == ProviderTask.workspace_id)
            .where(ProviderTask.run_date == run_date)
            .group_by(ProviderTask.workspace_id, Workspace.name, ProviderSubtask.platform_code, ProviderSubtask.status)
        ).all()  # fmt: skip
    by_key: dict[tuple[int, str], Breakdown] = {}
    subtasks: dict[str, int] = defaultdict(int)
    for ws_id, ws_name, platform, status, n in rows:
        item = by_key.setdefault((ws_id, platform), Breakdown(ws_id, ws_name, platform))
        item.counts[status] += n
        subtasks[status] += n
    breakdown = sorted(by_key.values(), key=lambda b: (b.workspace_name, b.platform_code))
    return DaySummary(run_date, tasks, dict(subtasks), breakdown)


@dataclass
class QueueStats:
    broker_queue: int | None  # Celery 队列里还没被 Worker 取走的消息数；Redis 连不上时为 None
    in_flight: dict[str, int]  # 未到终态的检测任务按状态
    overdue: int
    last_polled_at: datetime | None  # 最近一次轮询：长时间不动 = 轮询计划任务或 Worker 停了
    jobs: dict[str, int]  # 异步任务（文章生成、导出等）排队 / 运行中
    submission_paused: dict[str, Any] | None


def broker_queue_length() -> int | None:
    try:
        client = redis.Redis.from_url(get_settings().redis_url, socket_timeout=2, socket_connect_timeout=2)
        return int(client.llen(CELERY_QUEUE))
    except redis.RedisError:
        return None


def queue_stats() -> QueueStats:
    now = utcnow()
    with system_session() as s:
        in_flight = dict(
            s.execute(
                select(ProviderTask.status, func.count())
                .where(ProviderTask.status.not_in(FINAL))
                .group_by(ProviderTask.status)
            ).all()
        )
        overdue = s.scalar(
            select(func.count()).select_from(ProviderTask)
            .where(ProviderTask.status.in_(polling.POLLABLE), ProviderTask.timeout_at < now)
        ) or 0  # fmt: skip
        last_polled = s.scalar(select(func.max(ProviderTask.last_polled_at)))
        jobs = dict(
            s.execute(
                select(AsyncJob.status, func.count())
                .where(AsyncJob.status.in_(("queued", "running")))
                .group_by(AsyncJob.status)
            ).all()
        )
    return QueueStats(broker_queue_length(), in_flight, overdue, last_polled, jobs,
                      settings_store.get(settings_store.SUBMISSION_PAUSED))  # fmt: skip


def retry(task_id: int, actor: Actor) -> str:
    """repoll / resubmit / already_completed；投递由调用方做（与 CLI retry-task 同一套逻辑）。"""
    action = polling.retry_task(task_id)
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="provider_task", object_id=task_id,
                 detail={"retry": action})  # fmt: skip
    return action


def enqueue_now(
    workspace_id: int, brand_id: int | None, tier: str, run_date: date, actor: Actor
) -> scheduling.EnqueueResult:
    """某客户（某品牌）某层立即跑一次：手动补跑，不看频率，ID 追加 -m{n}，照样过配额闸。"""
    result = scheduling.enqueue(tier, run_date, manual=True, workspace_id=workspace_id, brand_id=brand_id)
    audit.record(
        audit.Action.MONITOR_RUN_NOW, actor, workspace_id=workspace_id, object_type="monitor",
        detail={"tier": tier, "run_date": str(run_date), "brand_id": brand_id,
                "created": len(result.created_task_ids), "skipped_by_quota": result.skipped_by_quota},
    )  # fmt: skip
    return result


def task_exists(task_id: int) -> bool:
    with system_session() as s:
        return s.get(ProviderTask, task_id) is not None
