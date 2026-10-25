"""外部心跳（A-15，《部署与运维方案》§13.1）。

每个计划任务的心跳地址配置为 HEARTBEAT_URL_<任务名>，如 HEARTBEAT_URL_ENQUEUE_CORE。
先读进程环境变量，再读项目根目录的 .env：宝塔计划任务不带这些环境变量，而 Settings 只解析
它声明过的字段（extra="ignore"），不会把 .env 里其余的键导出到环境变量。
开始 ping `/start`，成功 ping 本身，失败 ping `/fail`。心跳失败只记日志，绝不影响任务本身。
"""

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Literal

import httpx
from dotenv import dotenv_values

from app.config import dotenv_path
from app.core.logging import get_logger, log_external_call

log = get_logger(__name__)
State = Literal["start", "success", "fail"]


@lru_cache
def _dotenv() -> dict[str, str | None]:
    path = dotenv_path()
    return dotenv_values(path) if path and path.is_file() else {}


def env_value(key: str) -> str | None:
    """Settings 没声明的键（心跳地址、备份脚本用的变量）：先进程环境变量，再项目根目录的 .env。"""
    return os.environ.get(key) or _dotenv().get(key) or None


def heartbeat_url(job: str) -> str | None:
    return env_value("HEARTBEAT_URL_" + job.upper().replace("-", "_"))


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
