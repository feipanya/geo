"""复盘报告推送给客户（G-06，《开发执行方案》§6 M5 口径 2）：发布后推一次，可手动重推。

- 推什么：交付品牌、报告标题、周期、「本期结论」的前几条、客户视图的登录链接。不带附件、不带免登录链接，
  不出现系统名（白标）
- 推到哪：客户自己的企业微信 / 飞书群机器人与收件邮箱（delivery_setting，加密存）。成败按返回体的错误码判定，
  与我们自己的告警同一套（alerts.post_webhook）
- 推送期间不持有数据库连接；结果写回报告（pushed_at 只在至少一个渠道成功时记），每次写审计（只记各渠道成败）
"""

import re
from typing import Any

from pydantic import SecretStr

from app.config import get_settings
from app.core import mailer
from app.core.timeutil import BIZ_TZ, utcnow
from app.db.models import Report
from app.db.session import workspace_session
from app.services import alerts, delivery
from app.services.audit import Action, Actor, record

SUMMARY_ITEMS = 4
SUMMARY_CHARS = 400
_LIST = re.compile(r"^\s*(?:[-*+]|\d+[.、)）])\s+")


def summary(content_md: str) -> str:
    """「本期结论」一节的前几条，去掉 Markdown 记号；没有这一节就取正文开头。"""
    lines, inside = [], False
    for raw in content_md.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            if inside:
                break
            inside = line[3:].strip() == "本期结论"
            continue
        if inside and line:
            lines.append("· " + _LIST.sub("", line).replace("**", ""))
    if not lines:
        lines = [x.strip().replace("**", "") for x in content_md.splitlines() if x.strip() and not x.startswith("#")]
    text = "\n".join(lines[:SUMMARY_ITEMS])
    return text if len(text) <= SUMMARY_CHARS else text[: SUMMARY_CHARS - 1] + "…"


def login_link(report_id: int) -> str | None:
    """客户视图的登录页，登录后跳到这份报告。要登录才能看：不发免登录链接。"""
    base = get_settings().public_base_url
    return f"{base.rstrip('/')}/c/login?next=/reports/{report_id}" if base else None


def message(delivery_name: str, report: Report) -> tuple[str, str]:
    """(标题, 正文)：三个渠道用同一份纯文本。"""
    title = f"【{delivery_name}】{report.title}"
    body = [f"周期：{report.period_start} 至 {report.period_end}", "", "本期结论：", summary(report.content_md or "")]
    link = login_link(report.id)
    body += ["", f"登录查看完整报告：{link}" if link else "登录客户视图查看完整报告"]
    return title, "\n".join(body)


def send(targets: delivery.PushTargets, title: str, text: str) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    content = f"{title}\n{text}"
    if targets.wecom:
        wecom_body = {"msgtype": "text", "text": {"content": content}}
        results["wecom"] = alerts.post_webhook(SecretStr(targets.wecom), wecom_body, "errcode")
    if targets.feishu:
        body: dict[str, Any] = {"msg_type": "text", "content": {"text": content}}
        if targets.feishu_secret:
            body.update(alerts.feishu_sign(targets.feishu_secret))
        results["feishu"] = alerts.post_webhook(SecretStr(targets.feishu), body, "code")
    if targets.emails:
        try:
            mailer.send(targets.emails, title, text)
            results["email"] = {"ok": True, "recipients": len(targets.emails)}
        except mailer.MailError as exc:
            results["email"] = {"ok": False, "error": str(exc)}
    return results


def push(workspace_id: int, report_id: int, actor: Actor) -> dict[str, dict[str, Any]]:
    """推一份已发布的报告。没有配置渠道、报告不是已发布时什么也不发（返回说明）。"""
    with workspace_session(workspace_id) as s:
        report = s.get(Report, report_id)
        if report is None or report.status != "published":
            return {"skipped": {"ok": False, "error": "报告不是已发布状态"}}
        s.expunge(report)
    targets = delivery.push_targets(workspace_id)
    if not targets.any():
        return {"skipped": {"ok": False, "error": "客户没有配置推送渠道"}}
    title, text = message(delivery.resolve(workspace_id).name, report)
    results = send(targets, title, text)
    now = utcnow()
    with workspace_session(workspace_id) as s, s.begin():
        row = s.get(Report, report_id)
        row.push_result = {**results, "at": now.astimezone(BIZ_TZ).isoformat()}
        if any(r.get("ok") for r in results.values()):
            row.pushed_at = now
    record(Action.REPORT_PUSH, actor, workspace_id=workspace_id, object_type="report", object_id=report_id,
           detail={c: bool(r.get("ok")) for c, r in results.items()})  # fmt: skip
    return results


def send_test(workspace_id: int, actor: Actor) -> dict[str, dict[str, Any]]:
    """测试消息：逐个已配置的渠道发一条，返回各渠道结果与错误码。不碰任何报告。"""
    targets = delivery.push_targets(workspace_id)
    if not targets.any():
        return {"none": {"ok": False, "error": "还没有配置推送渠道"}}
    name = delivery.resolve(workspace_id).name
    sent_at = f"{utcnow().astimezone(BIZ_TZ):%Y-%m-%d %H:%M}"
    results = send(targets, f"【{name}】测试消息", f"发送于 {sent_at}（北京时间）。以后复盘报告发布时会推送到这里。")
    record(Action.CONFIG_CHANGE, actor, workspace_id=workspace_id, object_type="delivery_push_test",
           object_id=workspace_id, detail={c: bool(r.get("ok")) for c, r in results.items()})  # fmt: skip
    return results
