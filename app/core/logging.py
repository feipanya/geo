"""结构化 JSON 日志（A-12）。每次外部调用用 log_external_call 记一行。"""

import logging
import sys
from decimal import Decimal
from typing import Literal

import structlog

Component = Literal["api", "worker", "cli"]


def configure_logging(component: Component, level: int = logging.INFO) -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level, force=True)
    # httpx 自己的 INFO 日志会打出完整请求地址，而企业微信 webhook 的密钥就在 ?key= 里、飞书的在路径里，
    # 心跳地址也带令牌。对外调用一律由 log_external_call 记一行不含地址的记录，库自己的这条压到 WARNING
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=False),
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(ensure_ascii=False, default=str),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        cache_logger_on_first_use=True,
    )
    structlog.contextvars.bind_contextvars(component=component)


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)


def log_external_call(
    *,
    target: str,
    endpoint: str,
    latency_ms: int,
    status: str,
    cost: Decimal | None = None,
    ref: str | None = None,
    **extra: object,
) -> None:
    """target: provider / llm / oss / heartbeat；ref: consumer_task_id 或业务 id。"""
    get_logger("external").info(
        "external_call",
        target=target,
        endpoint=endpoint,
        latency_ms=latency_ms,
        status=status,
        cost=cost,
        ref=ref,
        **extra,
    )
