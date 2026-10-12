"""GET /api/admin/tasks/{task_id}：异步任务状态（《API 接口规范》§11）。"""

import uuid
from decimal import Decimal
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import CurrentUserDep
from app.services import jobs

router = APIRouter(prefix="/api/admin/tasks", tags=["tasks"])


class TaskOut(BaseModel):
    task_id: uuid.UUID
    job_type: str
    status: str
    progress: Decimal
    result: dict[str, Any] | None
    error: str | None


@router.get("/{task_id}")
def get_task(task_id: uuid.UUID, user: CurrentUserDep) -> TaskOut:
    job = jobs.get_visible(task_id, user)
    return TaskOut(
        task_id=job.public_id,
        job_type=job.job_type,
        status=job.status,
        progress=job.progress,
        result=job.result,
        error=job.error,
    )
