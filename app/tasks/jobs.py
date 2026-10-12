"""Celery 任务：薄壳，逻辑在 services（《开发执行方案》§1.2）。"""

from app.services import jobs
from app.tasks.celery_app import celery


@celery.task(name="jobs.sweep_stale")
def sweep_stale() -> int:
    return jobs.sweep_stale()
