"""回调（B-10，《API 接口规范》§10）：加速路径，可能丢失，系统正确性不依赖它。

收到即：校验密钥 → 记 callback_received_at → 返回要拉取的任务 id（由调用方投递）→ 立即 200。
绝不在回调里同步拉结果：跨境链路下同步处理极易超时，供应商会判回调失败。
重复回调安全：拉取入库本身幂等。
"""

import hmac

from sqlalchemy import select

from app.config import get_settings
from app.core.logging import get_logger
from app.core.money import json_loads_decimal
from app.core.timeutil import utcnow
from app.db.models import ProviderTask
from app.db.session import system_session
from app.providers import get_provider

log = get_logger(__name__)


class InvalidSecret(Exception):
    pass


def check_secret(secret: str) -> None:
    settings = get_settings()
    candidates = [settings.callback_secret, settings.callback_secret_previous]
    if not any(c and hmac.compare_digest(secret, c.get_secret_value()) for c in candidates):
        raise InvalidSecret


def handle(body: bytes) -> int | None:
    """返回需要拉取的 provider_task 本地 id；认不出的回调返回 None（照样 200，免得供应商反复重试）。"""
    try:
        payload = json_loads_decimal(body or b"{}")
    except ValueError:
        log.warning("callback_bad_json", size=len(body or b""))
        return None
    if not isinstance(payload, dict):
        return None
    provider_task_id = get_provider().parse_callback(payload)
    if not provider_task_id:
        log.warning("callback_unrecognized")
        return None
    with system_session() as s, s.begin():
        task = s.scalar(select(ProviderTask).where(ProviderTask.provider_task_id == provider_task_id))
        if task is None:
            log.warning("callback_unknown_task", provider_task_id=provider_task_id)
            return None
        if task.callback_received_at is None:
            task.callback_received_at = utcnow()
        return task.id
