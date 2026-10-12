"""外部心跳（A-15，《部署与运维方案》§13.1）。

每个计划任务的心跳地址放在环境变量 HEARTBEAT_URL_<任务名>，如 HEARTBEAT_URL_ENQUEUE_CORE。
开始 ping `/start`，成功 ping 本身，失败 ping `/fail`。心跳失败只记日志，绝不影响任务本身。
"""

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

import httpx

from app.core.logging import get_logger, log_external_call

log = get_logger(__name__)
State = Literal["start", "success", "fail"]


def heartbeat_url(job: str) -> str | None:
    return os.environ.get("HEARTBEAT_URL_" + job.upper().replace("-", "_")) or None


def ping(job: str, state: State) -> None:
    base = heartbeat_url(job)
    if not base:
        return
    url = base.rstrip("/") + ("" if state == "success" else f"/{state}")
    started = time.monotonic()
    try:
        resp = httpx.post(url, timeout=5)
        status = str(resp.status_code)
    except httpx.HTTPError as exc:
        status = f"error:{type(exc).__name__}"
    log_external_call(
        target="heartbeat", endpoint=job, status=status, latency_ms=int((time.monotonic() - started) * 1000)
    )


@contextmanager
def heartbeat(job: str) -> Iterator[None]:
    ping(job, "start")
    try:
        yield
    except BaseException:
        ping(job, "fail")
        raise
    ping(job, "success")
