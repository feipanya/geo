"""异步任务（A-16，《开发执行方案》§1.6）。状态以 async_job 表为准，Celery 不配结果后端。

- 运行中每 30 秒刷新 heartbeat_at；清扫任务把 5 分钟未刷新的 running 标为 failed，
  Worker 崩溃或被重启时前端不会无限转圈
- 排队超过 30 分钟仍未开始的也标为 failed：说明任务在队列里丢了
"""

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, or_, select, update

from app.core.errors import NotFound
from app.core.timeutil import utcnow
from app.db.models import AsyncJob
from app.db.session import system_session
from app.services.auth import CurrentUser

HEARTBEAT_INTERVAL = timedelta(seconds=30)
RUNNING_STALE_AFTER = timedelta(minutes=5)
QUEUED_STALE_AFTER = timedelta(minutes=30)


def create(
    job_type: str, *, workspace_id: int | None, created_by: int | None, params: dict[str, Any] | None = None
) -> AsyncJob:
    with system_session() as s, s.begin():
        job = AsyncJob(job_type=job_type, workspace_id=workspace_id, created_by=created_by, params=params)
        s.add(job)
        s.flush()
        s.refresh(job)
        return job


def active(job_type: str, workspace_id: int, **params: Any) -> AsyncJob | None:
    """同一对象上还在排队或运行的同类任务（防重复点击重复花钱）。params 按 JSON 字段逐个匹配。"""
    with system_session() as s:
        q = select(AsyncJob).where(AsyncJob.job_type == job_type, AsyncJob.workspace_id == workspace_id,
                                   AsyncJob.status.in_(("queued", "running")))  # fmt: skip
        for key, value in params.items():
            q = q.where(AsyncJob.params[key].astext == str(value))
        return s.scalar(q.order_by(AsyncJob.id.desc()).limit(1))


def status_of(job_id: int) -> str | None:
    with system_session() as s:
        return s.scalar(select(AsyncJob.status).where(AsyncJob.id == job_id))


def mark_running(job_id: int, celery_task_id: str | None = None) -> None:
    now = utcnow()
    with system_session() as s, s.begin():
        s.execute(
            update(AsyncJob)
            .where(AsyncJob.id == job_id, AsyncJob.status == "queued")
            .values(status="running", started_at=now, heartbeat_at=now, celery_task_id=celery_task_id)
        )


def beat(job_id: int, progress: Decimal | None = None) -> None:
    values: dict[str, Any] = {"heartbeat_at": utcnow()}
    if progress is not None:
        values["progress"] = max(Decimal(0), min(Decimal(1), progress))
    with system_session() as s, s.begin():
        s.execute(update(AsyncJob).where(AsyncJob.id == job_id, AsyncJob.status == "running").values(**values))


def finish(job_id: int, result: dict[str, Any] | None = None) -> None:
    _close(job_id, status="succeeded", result=result, progress=Decimal(1))


def fail(job_id: int, error: str) -> None:
    _close(job_id, status="failed", error=error[:2000])


def _close(job_id: int, **values: Any) -> None:
    with system_session() as s, s.begin():
        s.execute(
            update(AsyncJob)
            .where(AsyncJob.id == job_id, AsyncJob.status.in_(("queued", "running")))
            .values(finished_at=utcnow(), **values)
        )


def sweep_stale(now: datetime | None = None) -> int:
    now = now or utcnow()
    with system_session() as s, s.begin():
        return s.execute(
            update(AsyncJob)
            .where(
                or_(
                    and_(
                        AsyncJob.status == "running",
                        func.coalesce(AsyncJob.heartbeat_at, AsyncJob.started_at) < now - RUNNING_STALE_AFTER,
                    ),
                    and_(AsyncJob.status == "queued", AsyncJob.created_at < now - QUEUED_STALE_AFTER),
                )
            )
            .values(
                status="failed",
                finished_at=now,
                error=func.coalesce(AsyncJob.error, "Worker 无响应或任务在队列中丢失（清扫任务标记）"),
            )
        ).rowcount


def get_visible(public_id: uuid.UUID, user: CurrentUser) -> AsyncJob:
    """只能看到自己有权限的客户下的任务；系统级任务（workspace_id 为空）仅 owner 可见。"""
    with system_session() as s, s.begin():
        row = s.scalar(select(AsyncJob).where(AsyncJob.public_id == public_id))
    if row is None:
        raise NotFound()
    if row.workspace_id is None:
        if not user.is_owner:
            raise NotFound()
    elif not user.roles_in(row.workspace_id):
        raise NotFound()
    return row
