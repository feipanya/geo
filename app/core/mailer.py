"""发邮件（M5：告警与报告推送共用）。标准库 smtplib，不加依赖；Worker 里 gevent 已给 socket 打补丁，不阻塞。

没配 SMTP 时抛 MailNotConfigured，调用方把这个渠道记为失败。收件人与密码都不进日志。
"""

import smtplib
import ssl
import time
from email.message import EmailMessage

from app.config import get_settings
from app.core.logging import log_external_call

TIMEOUT_SECONDS = 10


class MailError(RuntimeError):
    pass


class MailNotConfigured(MailError):
    pass


def configured() -> bool:
    s = get_settings()
    return bool(s.smtp_host and s.smtp_from)


def send(to: list[str], subject: str, body: str) -> None:
    settings = get_settings()
    if not configured():
        raise MailNotConfigured("未配置邮件（SMTP_HOST / SMTP_FROM）")
    if not to:
        raise MailError("没有收件人")
    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg.set_content(body)
    context = ssl.create_default_context()
    started = time.monotonic()
    try:
        if settings.smtp_tls == "ssl":
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, timeout=TIMEOUT_SECONDS, context=context
            )
        else:
            server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=TIMEOUT_SECONDS)
            server.starttls(context=context)
        with server:
            if settings.smtp_user and settings.smtp_password:
                server.login(settings.smtp_user, settings.smtp_password.get_secret_value())
            server.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        latency = int((time.monotonic() - started) * 1000)
        log_external_call(target="smtp", endpoint="send", status=f"error:{type(exc).__name__}", latency_ms=latency)
        raise MailError(f"{type(exc).__name__}: {str(exc)[:200]}") from exc
    log_external_call(target="smtp", endpoint="send", status="ok", latency_ms=int((time.monotonic() - started) * 1000))
