"""告警（H-10 的 MVP 形态：规则阈值在 alert_rule，渠道与接收人走配置）。

- 先写 alert_log，再在事务外推送企业微信 / 飞书 / 邮件，推送结果回写 channel_result
- 静默期：同一规则、同一标题在 silence_minutes 内只推一次，避免同一问题反复轰炸
- 推送失败只记录，不抛异常——告警链路不能反过来拖垮业务
- 规则停用（H-10）：最具体的那条规则（客户级优先）停用时不再记录与推送；critical 级（余额耗尽等）不受停用影响
- 渠道与接收人按规则推送；没有规则时推送到全部已配置渠道。规则里的渠道一个都没配置时同样推到全部已配置渠道
  （默认规则都写企业微信，只配了飞书的服务器否则一条告警都收不到），结果里标 fallback
- 推送成败按返回体判定（M5）：企业微信、飞书出错时 HTTP 照样 200，错误码在返回体里；只看状态码会把失败记成成功
- 推送失败的 high / critical 告警由 `retry-alerts` 重推，最多 3 次（迁移 015 的 push_attempts）
"""

import base64
import hashlib
import hmac
import time
from datetime import timedelta
from enum import StrEnum
from typing import Any

import httpx
from pydantic import SecretStr
from sqlalchemy import or_, select, update

from app.config import get_settings
from app.core import mailer
from app.core.logging import get_logger
from app.core.timeutil import BIZ_TZ, utcnow
from app.db.models import AlertLog, AlertRule
from app.db.session import system_session

log = get_logger(__name__)

CHANNELS = ("wecom", "feishu", "email")
RETRY_LEVELS = ("high", "critical")
MAX_PUSH_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=5)  # 刚写入的可能还在推送中，不抢
RETRY_WITHIN = timedelta(hours=24)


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
            title=title, message=message, triggered_at=now, push_attempts=1,
        )  # fmt: skip
        s.add(entry)
        s.flush()
        entry_id = entry.id
    log.warning("alert", rule_type=rule_type, level=level.value, title=title, workspace_id=workspace_id)
    return _deliver(entry_id, level, title, message, channels, recipients)


def _deliver(
    entry_id: int, level: Level, title: str, message: str, channels: list[str] | None, recipients: list[str]
) -> AlertLog:
    results = push(level, title, message, channels, recipients)
    with system_session() as s, s.begin():
        row = s.get(AlertLog, entry_id)
        row.notified_at = utcnow() if any(r.get("ok") for r in results.values()) else None
        row.channel_result = results
    return row


def retry_failed() -> int:
    """`retry-alerts`（每 10 分钟）：high / critical 级、全部渠道都没推成功的告警重推。返回这次送达的条数。

    先用条件 UPDATE 把推送次数加一（认领）再推：两个进程同时跑也不会把同一条推两次。
    """
    now = utcnow()
    pending = (
        AlertLog.level.in_(RETRY_LEVELS),
        AlertLog.notified_at.is_(None),
        AlertLog.push_attempts < MAX_PUSH_ATTEMPTS,
        AlertLog.triggered_at > now - RETRY_WITHIN,
        AlertLog.triggered_at < now - RETRY_AFTER,
    )
    with system_session() as s:
        ids = list(s.scalars(select(AlertLog.id).where(*pending).order_by(AlertLog.id)))
    delivered = 0
    for alert_id in ids:
        with system_session() as s, s.begin():
            claimed = s.execute(
                update(AlertLog)
                .where(AlertLog.id == alert_id, *pending)
                .values(push_attempts=AlertLog.push_attempts + 1)
                .returning(AlertLog.level, AlertLog.title, AlertLog.message, AlertLog.rule_id)
            ).first()
            if claimed is None:
                continue
            rule = s.get(AlertRule, claimed.rule_id) if claimed.rule_id else None
            channels = list(rule.channels) if rule else None
            recipients = list(rule.recipients or ()) if rule else []
        row = _deliver(alert_id, Level(claimed.level), claimed.title, claimed.message or "", channels, recipients)
        delivered += row.notified_at is not None
    return delivered


def send_test(channel: str | None = None) -> dict[str, dict[str, Any]]:
    """测试消息：走真实推送链路，不写告警记录。指定的渠道没配置时记为失败。"""
    sent_at = f"{utcnow().astimezone(BIZ_TZ):%Y-%m-%d %H:%M:%S}"
    message = f"发送于 {sent_at}（北京时间）。收到即说明这个渠道可用，不用处理。"
    return push(Level.LOW, "告警链路测试", message, [channel] if channel else None, strict=channel is not None)


def configured_channels() -> dict[str, bool]:
    s = get_settings()
    return {
        "wecom": s.alert_wecom_webhook is not None,
        "feishu": s.alert_feishu_webhook is not None,
        "email": mailer.configured() and bool(_emails(s.alert_email_to)),
    }


def _emails(value: str | None) -> list[str]:
    return [x.strip() for x in (value or "").split(",") if "@" in x]


def push(
    level: Level, title: str, message: str, channels: list[str] | None = None, recipients: list[str] | None = None,
    *, strict: bool = False,
) -> dict[str, dict[str, Any]]:  # fmt: skip
    """推到各渠道，返回 {渠道: 结果}。strict：指定的渠道没配置时记失败，不兜底到其他渠道（测试消息用）。"""
    settings = get_settings()
    names = [r for r in recipients or () if "@" not in r]
    emails = [*_emails(settings.alert_email_to), *(r.strip() for r in recipients or () if "@" in r)]
    if names:
        message = f"{message}\n通知：{'、'.join(names)}"
    text = f"【GEO {level.value.upper()}】{title}\n{message}"
    ready = {c for c, ok in configured_channels().items() if ok}
    if emails and mailer.configured():
        ready.add("email")  # 没配 ALERT_EMAIL_TO，但规则接收人里写了邮箱
    wanted = set(CHANNELS) if channels is None else set(channels)
    targets = wanted & ready
    results: dict[str, dict[str, Any]] = {}
    body: dict[str, Any]
    if strict:
        results.update({c: {"ok": False, "error": "未配置"} for c in wanted - ready})
    elif not targets and ready:
        targets = ready  # 规则里的渠道一个都没配：宁可推到别的渠道，也不能把告警丢掉
        results["fallback"] = {"note": f"规则渠道 {'、'.join(sorted(wanted))} 都未配置，改推已配置的渠道"}
    if "wecom" in targets:
        body = {"msgtype": "text", "text": {"content": text}}
        results["wecom"] = post_webhook(settings.alert_wecom_webhook, body, "errcode")
    if "feishu" in targets:
        body = {"msg_type": "text", "content": {"text": text}}
        if settings.alert_feishu_secret is not None:
            body.update(feishu_sign(settings.alert_feishu_secret.get_secret_value()))
        results["feishu"] = post_webhook(settings.alert_feishu_webhook, body, "code")
    if "email" in targets:
        try:
            mailer.send(emails, f"【GEO {level.value.upper()}】{title}", message)
            results["email"] = {"ok": True}
        except mailer.MailError as exc:
            results["email"] = {"ok": False, "error": str(exc)}
    if not results:
        results["none"] = {"ok": False, "error": "未配置任何告警渠道"}
    return results


def post_webhook(url: SecretStr | None, body: dict[str, Any], code_key: str) -> dict[str, Any]:
    """成功 = HTTP 2xx 且返回体的错误码为 0。结果里不放地址（地址本身就是凭据）。"""
    if url is None:
        return {"ok": False, "error": "未配置"}
    try:
        resp = httpx.post(url.get_secret_value(), json=body, timeout=5)
    except httpx.HTTPError as exc:
        return {"ok": False, "error": type(exc).__name__}
    out: dict[str, Any] = {"status": resp.status_code}
    try:
        data = resp.json()
    except ValueError:
        return {**out, "ok": False, "error": "返回不是 JSON"}
    if not isinstance(data, dict):
        return {**out, "ok": False, "error": "返回格式不对"}
    code = data.get(code_key, data.get("StatusCode"))  # 飞书旧版接口用 StatusCode
    out["errcode"] = code
    out["errmsg"] = str(data.get("errmsg") or data.get("msg") or data.get("StatusMessage") or "")[:200]
    out["ok"] = resp.status_code < 300 and code == 0
    return out


def feishu_sign(secret: str) -> dict[str, str]:
    """飞书自定义机器人的签名校验：以「时间戳 + 换行 + 密钥」为 key，对空串做 HmacSHA256，再 Base64。"""
    timestamp = str(int(time.time()))
    digest = hmac.new(f"{timestamp}\n{secret}".encode(), digestmod=hashlib.sha256).digest()
    return {"timestamp": timestamp, "sign": base64.b64encode(digest).decode()}
