"""系统健康（H-18，《管理端功能设计》§7.10）：磁盘、内存、数据库、Redis 与队列、检测管道。

每项给出 ok / warn / error 和一句说明，页面上一眼能看出哪里要处理；阈值与告警规则一致（磁盘取 alert_rule.disk）。
备份与计划任务是否按时执行由外部心跳服务盯着（服务器宕机时这台机器发不出告警），这里不重复。
"""

import os
import shutil
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import redis
from sqlalchemy import func, select, text

from app.config import get_settings
from app.core.timeutil import utcnow
from app.db.models import ProviderTask
from app.db.session import system_session
from app.services import alerts, ops, settings_store

POLL_STALE = timedelta(minutes=15)  # 轮询每 3 分钟一次；15 分钟没动 = 计划任务或 Worker 停了
MEMORY_WARN = 90


@dataclass
class Check:
    key: str
    title: str
    status: str  # ok / warn / error
    detail: str
    value: float | int | None = None  # 百分比、毫秒、条数等，前端画进度条用


def _disk(path: str, label: str, limit: int) -> Check:
    try:
        usage = shutil.disk_usage(path)
    except OSError as exc:
        return Check(f"disk:{label}", f"磁盘（{label}）", "error", f"读取失败：{exc}")
    percent = round(usage.used / usage.total * 100, 1)
    status = "error" if percent >= 95 else "warn" if percent >= limit else "ok"
    free_gb = usage.free / 1024**3
    detail = f"已用 {percent}%，剩余 {free_gb:.1f} GB（告警线 {limit}%）"
    return Check(f"disk:{label}", f"磁盘（{label}）", status, detail, percent)


def _memory() -> Check:
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, value = line.partition(":")
            info[key] = int(value.split()[0])
        percent = round((1 - info["MemAvailable"] / info["MemTotal"]) * 100, 1)
    except (OSError, KeyError, ValueError):
        return Check("memory", "内存", "warn", "当前系统读不到 /proc/meminfo")
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else None
    detail = f"已用 {percent}%（共 {info['MemTotal'] / 1024**2:.1f} GB）" + (f"，1 分钟负载 {load:.2f}" if load else "")
    return Check("memory", "内存", "warn" if percent >= MEMORY_WARN else "ok", detail, percent)


def _database() -> Check:
    started = time.monotonic()
    try:
        with system_session() as s:
            s.execute(text("SELECT 1"))
            conns = s.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"))
            size = s.scalar(text("SELECT pg_database_size(current_database())"))
    except Exception as exc:  # noqa: BLE001  健康检查本身不能抛
        return Check("database", "数据库", "error", f"连接失败：{type(exc).__name__}")
    ms = int((time.monotonic() - started) * 1000)
    return Check("database", "数据库", "warn" if ms > 500 else "ok",
                 f"响应 {ms} ms，当前连接 {conns} 个，库大小 {size / 1024**3:.2f} GB", ms)  # fmt: skip


def _redis() -> Check:
    try:
        client = redis.Redis.from_url(get_settings().redis_url, socket_timeout=2, socket_connect_timeout=2)
        info = client.info("memory")
        queue = int(client.llen(ops.CELERY_QUEUE))
    except redis.RedisError as exc:
        return Check("redis", "Redis 与队列", "error", f"连接失败：{type(exc).__name__}（Worker 收不到任务）")
    status = "warn" if queue > 500 else "ok"
    return Check("redis", "Redis 与队列", status,
                 f"内存 {info.get('used_memory_human', '?')}，队列积压 {queue} 条", queue)  # fmt: skip


def _pipeline() -> list[Check]:
    now = utcnow()
    with system_session() as s:
        last = s.scalar(select(func.max(ProviderTask.last_polled_at)))
        in_flight = s.scalar(
            select(func.count()).select_from(ProviderTask)
            .where(ProviderTask.status.in_(("submitted", "processing", "timeout")))
        ) or 0  # fmt: skip
    out = []
    if in_flight and (last is None or now - last > POLL_STALE):
        detail = f"有 {in_flight} 个在途任务，但超过 15 分钟没有轮询：检查 poll 计划任务与 Worker"
        out.append(Check("poll", "轮询", "error", detail, in_flight))
    else:
        detail = f"在途任务 {in_flight} 个" + (f"，最近一次轮询 {last:%m-%d %H:%M} UTC" if last else "")
        out.append(Check("poll", "轮询", "ok", detail, in_flight))
    paused = settings_store.get(settings_store.SUBMISSION_PAUSED)
    out.append(Check("submission", "提交", "error" if paused else "ok",
                     f"已暂停：{paused.get('reason')}" if paused else "正常"))  # fmt: skip
    return out


def checks() -> list[Check]:
    limit = int(alerts.threshold("disk").get("percent", 85))
    items = [_disk("/", "系统盘", limit)]
    storage = get_settings().local_storage_dir if get_settings().storage_backend == "local" else None
    if storage and os.path.isdir(storage):
        items.append(_disk(storage, "本地存储", limit))
    return [*items, _memory(), _database(), _redis(), *_pipeline()]
