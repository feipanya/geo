"""POST /hook/mlzs/{secret}：供应商回调（B-10）。不进 OpenAPI，路径里的密钥不进任何日志。"""

from fastapi import APIRouter, Request

from app.core.errors import NotFound
from app.services.monitoring import callback

router = APIRouter(include_in_schema=False)


@router.post("/hook/mlzs/{secret}")
async def provider_callback(secret: str, request: Request) -> dict[str, bool]:
    try:
        callback.check_secret(secret)
    except callback.InvalidSecret:
        raise NotFound() from None  # 密钥不对一律 404，不暴露端点存在
    body = await request.body()
    from app.tasks import monitor  # 延迟导入：只有回调真正到达时才需要 Celery

    task_id = callback.handle(body)
    if task_id is not None:
        monitor.fetch.delay(task_id)
    return {"ok": True}
