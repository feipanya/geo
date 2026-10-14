"""告警（H-10 的 MVP 形态：规则阈值在 alert_rule，渠道与接收人走配置）。

- 先写 alert_log，再在事务外推送企业微信 / 飞书，推送结果回写 channel_result
- 静默期：同一规则、同一标题在 silence_minutes 内只推一次，避免同一问题反复轰炸
- 推送失败只记录，不抛异常——告警链路不能反过来拖垮业务
- 规则停用（H-10）：最具体的那条规则（客户级优先）停用时不再记录与推送；critical 级（余额耗尽等）不受停用影响
- 渠道与接收人按规则推送；没有规则时推送到全部已配置渠道
"""

from datetime import timedelta
from enum import StrEnum
from typing import Any

import httpx
from sqlalchemy import or_, select

from app.config import get_settings
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db.models import AlertLog, AlertRule
from app.db.session import system_session

log = get_logger(__name__)


class Level(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


def _rule(s: Any, rule_type: str, workspace_id: int | None, *, active_only: bool = True) -> AlertRule | None:
    """客户级规则优先于全局规则。"""
    q = select(AlertRule).where(
        AlertRule.rule_type == rule_type,
        or_(AlertRule.workspace_id.is_(None), AlertRule.workspace_id == workspace_id),
    )
    rows = s.scalars(q.where(AlertRule.is_active) if active_only else q).all()
    return sorted(rows, key=lambda r: r.workspace_id is None)[0] if rows else None


def threshold(rule_type: str, workspace_id: int | None = None) -> dict[str, Any]:
    with system_session() as s:
        rule = _rule(s, rule_type, workspace_id)
        return dict(rule.threshold) if rule else {}


def raise_alert(
    rule_type: str, level: Level, title: str, message: str, *, workspace_id: int | None = None
) -> AlertLog | None:
    """返回写入的告警记录；被静默期吞掉时返回 None。"""
    now = utcnow()
    with system_session() as s, s.begin():
        rule = _rule(s, rule_type, workspace_id, active_only=False)
        if rule is not None and not rule.is_active and level is not Level.CRITICAL:
            log.info("alert_suppressed", rule_type=rule_type, title=title, workspace_id=workspace_id)
            return None
        silence = timedelta(minutes=rule.silence_minutes if rule else 60)
        channels = list(rule.channels) if rule else None
        recipients = list(rule.recipients or ()) if rule else []
        recent = s.scalar(
            select(AlertLog.id).where(
                AlertLog.title == title,
                AlertLog.workspace_id.is_(None) if workspace_id is None else AlertLog.workspace_id == workspace_id,
                AlertLog.triggered_at > now - silence,
            )
        )
        if recent:
            return None
        entry = AlertLog(
            rule_id=rule.id if rule else None, workspace_id=workspace_id, level=level.value,
            title=title, message=message, triggered_at=now,
        )  # fmt: skip
        s.add(entry)
        s.flush()
        entry_id = entry.id
    log.warning("alert", rule_type=rule_type, level=level.value, title=title, workspace_id=workspace_id)
    if recipients:
        message = f"{message}\n通知：{'、'.join(recipients)}"
    results = _push(level, title, message, channels)
    with system_session() as s, s.begin():
        row = s.get(AlertLog, entry_id)
        row.notified_at = utcnow() if any(r.get("ok") for r in results.values()) else None
        row.channel_result = results
    return row


def _push(level: Level, title: str, message: str, channels: list[str] | None = None) -> dict[str, dict[str, Any]]:
    settings = get_settings()
    text = f"【GEO {level.value.upper()}】{title}\n{message}"
    targets = {
        "wecom": (settings.alert_wecom_webhook, {"msgtype": "text", "text": {"content": text}}),
        "feishu": (settings.alert_feishu_webhook, {"msg_type": "text", "content": {"text": text}}),
    }
    results: dict[str, dict[str, Any]] = {}
    for name, (url, body) in targets.items():
        if url is None or (channels is not None and name not in channels):
            continue
        try:
            resp = httpx.post(url.get_secret_value(), json=body, timeout=5)
            results[name] = {"ok": resp.status_code < 300, "status": resp.status_code}
        except httpx.HTTPError as exc:
            results[name] = {"ok": False, "error": type(exc).__name__}
    if not results:
        results["none"] = {"ok": False, "error": "未配置任何告警渠道"}
    return results
