"""Sentry 接入。回调路径里含密钥，上报前必须脱敏（《部署与运维方案》§10）。"""

import re
from typing import Any

import sentry_sdk

_HOOK_SECRET = re.compile(r"(/hook/[^/]+/)[^/?#\s]+")


def scrub_hook_secret(text: str) -> str:
    return _HOOK_SECRET.sub(r"\1***", text)


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_hook_secret(value)
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def before_send(event: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any]:
    return _scrub(event)


def init_sentry(dsn: str | None, *, environment: str, component: str) -> None:
    if not dsn:
        return
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        before_send=before_send,
        before_send_transaction=before_send,
        send_default_pii=False,
    )
    sentry_sdk.set_tag("component", component)
