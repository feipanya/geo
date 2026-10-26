"""告警链路实测（M5 第 2 批，《功能需求清单》§J「告警链路实测有效」）。

本地起 HTTP 桩接收真实请求（标准库 http.server，真实的 HTTP 往返，不 mock httpx）：余额耗尽、供应商侧任务失败、
pending 超时各触发一次，确认桩收到消息、记录为已送达；桩返回错误码时必须记为失败，重推后送达。
企业微信、飞书出错时 HTTP 照样 200，只看状态码会把失败记成成功——这是本批要防的。
"""

import base64
import hashlib
import hmac
import json
import threading
from datetime import date, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select, update

from app.config import get_settings
from app.core import mailer
from app.core.timeutil import biz_date, utcnow
from app.db.models import AlertLog, AlertRule, Brand, MonitorConfig, ProviderTask, Question, Workspace
from app.db.session import system_session
from app.providers import mock
from app.providers.base import TaskStatus
from app.services import alert_admin, alerts, finance, settings_store
from app.services.monitoring import polling, scheduling, submit

RUN = date(2026, 10, 12)
BALANCE_TITLE = "检测 API 余额已耗尽，提交已全部暂停"


@pytest.fixture
def stub(monkeypatch):
    """企业微信与飞书各一个地址；reply / status 可改，用来模拟「HTTP 200 但错误码非 0」。"""
    state = SimpleNamespace(received=[], reply={"errcode": 0, "errmsg": "ok", "code": 0, "msg": "success"}, status=200)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.received.append({"path": self.path, "body": body})
            data = json.dumps(state.reply).encode()
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    settings = get_settings().model_copy(update={
        "alert_wecom_webhook": SecretStr(f"{base}/wecom"), "alert_feishu_webhook": SecretStr(f"{base}/feishu"),
        "alert_feishu_secret": SecretStr("feishu-sign-secret"),
    })  # fmt: skip
    monkeypatch.setattr(alerts, "get_settings", lambda: settings)
    monkeypatch.setattr(mailer, "get_settings", lambda: settings)
    state.settings = settings
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def _clean():
    mock.reset()
    yield
    mock.reset()
    settings_store.delete(settings_store.SUBMISSION_PAUSED)
    settings_store.delete(settings_store.PROVIDER_BALANCE)


def _forget(*titles_like: str) -> None:
    """全局告警按标题算静默期：先删掉别的用例留下的同名告警，否则这次会被静默吞掉。"""
    with system_session() as s, s.begin():
        for t in titles_like:
            s.execute(delete(AlertLog).where(AlertLog.title.like(t)))


def _log(title_like: str) -> AlertLog:
    with system_session() as s:
        return s.scalars(select(AlertLog).where(AlertLog.title.like(title_like)).order_by(AlertLog.id.desc())).first()


def _texts(stub, path: str) -> list[str]:
    out = []
    for r in stub.received:
        if r["path"] == path:
            b = r["body"]
            out.append(b["text"]["content"] if path == "/wecom" else b["content"]["text"])
    return out


def _brand(make_workspace) -> tuple[int, int]:
    ws = make_workspace()
    with system_session() as s, s.begin():
        s.get(Workspace, ws).status = "active"
        brand = Brand(workspace_id=ws, name="乐朋塔")
        s.add(brand)
        s.flush()
        s.add(Question(workspace_id=ws, brand_id=brand.id, text="问题0", tier="core"))
        s.add(MonitorConfig(workspace_id=ws, brand_id=brand.id, tier="core", platform_codes=["doubao"],
                            mode="search", frequency_type="daily"))  # fmt: skip
        return ws, brand.id


def test_balance_exhausted_reaches_channel(stub):
    _forget(BALANCE_TITLE)
    mock.register_scenario("balance-", mock.MockScenario(balance=Decimal("0")))
    finance.check_balance()
    assert any(BALANCE_TITLE in t for t in _texts(stub, "/wecom"))  # 默认规则的渠道是企业微信
    row = _log(BALANCE_TITLE)
    assert row.notified_at is not None and row.level == "critical"
    assert row.channel_result["wecom"] == {"status": 200, "errcode": 0, "errmsg": "ok", "ok": True}
    assert "127.0.0.1" not in json.dumps(row.channel_result)  # webhook 地址本身是凭据，不进记录


def test_provider_side_failure_reaches_channels(stub, make_workspace):
    ws, _ = _brand(make_workspace)
    mock.register_scenario(f"{ws}-", mock.MockScenario(poll_status=TaskStatus.FAILED))
    [tid] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    submit.submit_task(tid)
    polling.poll_task(tid)
    assert any("在供应商侧失败" in t for t in _texts(stub, "/wecom"))
    assert _log("%在供应商侧失败").notified_at is not None


def test_pending_timeout_reaches_channels(stub, make_workspace):
    ws, brand_id = _brand(make_workspace)
    _forget("% 个检测任务超时未完成")
    past = utcnow() - timedelta(hours=1)
    with system_session() as s, s.begin():
        s.add_all(
            ProviderTask(
                workspace_id=ws,
                brand_id=brand_id,
                provider="mock",
                consumer_task_id=f"{ws}-overdue-{i}",
                provider_task_id=f"p-{ws}-{i}",
                run_date=RUN,
                tier="core",
                batch_seq=i,
                status="submitted",
                submitted_at=past,
                timeout_at=past,
                last_polled_at=utcnow(),
            )  # fmt: skip
            for i in range(alerts.threshold("pending_timeout").get("count", 10))
        )
    try:
        assert polling.plan_cycle().overdue >= 10
        assert any("个检测任务超时未完成" in t for t in _texts(stub, "/wecom"))
        assert _log("% 个检测任务超时未完成").notified_at is not None
    finally:  # 共用一个库：超时任务不清掉，后面每个轮询周期都会把它们算进去
        with system_session() as s, s.begin():
            s.execute(delete(ProviderTask).where(ProviderTask.workspace_id == ws))


def test_error_code_in_200_is_failure_then_retry_delivers(stub, make_workspace):
    ws = make_workspace()
    stub.reply = {"errcode": 93000, "errmsg": "invalid webhook url", "code": 19021, "msg": "sign match fail"}
    row = alerts.raise_alert("task_failure", alerts.Level.HIGH, f"重推测试 {ws}", "x", workspace_id=ws)
    assert row.notified_at is None  # HTTP 200，但错误码非 0：没送达
    assert row.channel_result["wecom"]["ok"] is False and row.channel_result["wecom"]["errcode"] == 93000

    assert alerts.retry_failed() == 0  # 刚写入 5 分钟内不抢（可能还在推送）
    with system_session() as s, s.begin():
        s.execute(update(AlertLog).where(AlertLog.id == row.id).values(triggered_at=utcnow() - timedelta(minutes=6)))
    assert alerts.retry_failed() == 0  # 还是失败：推送次数加一
    stub.reply = {"errcode": 0, "errmsg": "ok", "code": 0, "msg": "success"}
    assert alerts.retry_failed() == 1
    with system_session() as s:
        again = s.get(AlertLog, row.id)
        assert again.notified_at is not None and again.push_attempts == 3
    assert alerts.retry_failed() == 0  # 已送达的不再推


def test_retry_gives_up_after_three_attempts(stub, make_workspace):
    ws = make_workspace()
    stub.status, stub.reply = 500, {"errcode": -1}
    row = alerts.raise_alert("task_failure", alerts.Level.CRITICAL, f"放弃测试 {ws}", "x", workspace_id=ws)
    with system_session() as s, s.begin():
        s.execute(update(AlertLog).where(AlertLog.id == row.id).values(triggered_at=utcnow() - timedelta(minutes=6)))
    for _ in range(4):
        alerts.retry_failed()
    with system_session() as s:
        assert s.get(AlertLog, row.id).push_attempts == alerts.MAX_PUSH_ATTEMPTS


def test_unconfigured_rule_channel_falls_back(stub, make_workspace, monkeypatch):
    """默认规则都写企业微信；服务器只配了飞书时也必须推出去，不能静默丢掉。"""
    ws = make_workspace()
    monkeypatch.setattr(alerts, "get_settings", lambda: stub.settings.model_copy(update={"alert_wecom_webhook": None}))
    row = alerts.raise_alert("task_failure", alerts.Level.HIGH, f"兜底测试 {ws}", "x", workspace_id=ws)
    assert row.notified_at is not None and row.channel_result["feishu"]["ok"] is True
    assert "fallback" in row.channel_result and "wecom" not in row.channel_result


def test_email_channel_and_recipients(stub, make_workspace, monkeypatch):
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout, context):
            sent.append({"host": host, "port": port})

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, user, password):
            sent[-1]["login"] = user

        def send_message(self, msg):
            sent[-1].update(to=msg["To"], subject=msg["Subject"], body=msg.get_content())

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    with_mail = stub.settings.model_copy(update={
        "smtp_host": "smtp.example.com", "smtp_from": "geo@example.com", "smtp_user": "geo@example.com",
        "smtp_password": SecretStr("pw"), "alert_email_to": "ops@example.com",
    })  # fmt: skip
    monkeypatch.setattr(alerts, "get_settings", lambda: with_mail)
    monkeypatch.setattr(mailer, "get_settings", lambda: with_mail)
    ws = make_workspace()
    with system_session() as s, s.begin():
        s.add(AlertRule(workspace_id=ws, rule_type="disk", threshold={"percent": 85}, channels=["email"],
                        recipients=["boss@example.com", "张三"], silence_minutes=60))  # fmt: skip
    row = alerts.raise_alert("disk", alerts.Level.HIGH, f"磁盘测试 {ws}", "磁盘 90%", workspace_id=ws)
    assert row.notified_at is not None and set(row.channel_result) == {"email"}
    [mail] = sent
    assert mail["to"] == "ops@example.com, boss@example.com" and mail["port"] == 465
    assert "磁盘测试" in mail["subject"] and "通知：张三" in mail["body"]

    assert alerts.send_test("email")["email"]["ok"] is True


def test_test_message_endpoint(client, owner_headers_for_alerts, stub):
    r = client.post("/api/system/alert-rules/test", headers=owner_headers_for_alerts, json={})
    assert r.status_code == 200 and r.json()["wecom"]["ok"] is True and r.json()["feishu"]["ok"] is True
    [feishu] = [x["body"] for x in stub.received if x["path"] == "/feishu"]
    assert "告警链路测试" in feishu["content"]["text"]
    # 飞书签名：以「时间戳 + 换行 + 密钥」为 key，对空串做 HmacSHA256 再 Base64
    key = f"{feishu['timestamp']}\nfeishu-sign-secret".encode()
    assert feishu["sign"] == base64.b64encode(hmac.new(key, digestmod=hashlib.sha256).digest()).decode()
    r = client.post("/api/system/alert-rules/test", headers=owner_headers_for_alerts, json={"channel": "email"})
    assert r.json() == {"email": {"ok": False, "status": None, "errcode": None, "errmsg": None, "error": "未配置",
                                  "note": None}}  # fmt: skip
    rules = client.get("/api/system/alert-rules", headers=owner_headers_for_alerts).json()
    assert rules["configured"] == {"wecom": True, "feishu": True, "email": False}


@pytest.fixture
def owner_headers_for_alerts(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def test_service_expiry_only_running_clients_and_daily_after(make_workspace, client, owner_headers_for_alerts):
    today = biz_date()
    expired, suspended, soon, later = (make_workspace() for _ in range(4))
    with system_session() as s, s.begin():
        for ws, status, end in [
            (expired, "active", today - timedelta(days=3)),
            (suspended, "suspended", today),
            (soon, "trial", today + timedelta(days=15)),
            (later, "active", today + timedelta(days=40)),
        ]:
            w = s.get(Workspace, ws)
            w.status, w.service_end = status, end  # fmt: skip
        names = {ws: s.get(Workspace, ws).name for ws in (expired, suspended, soon)}
    alert_admin.evaluate(today)
    with system_session() as s:
        titles = set(
            s.scalars(select(AlertLog.title).where(AlertLog.workspace_id.in_([expired, suspended, soon, later])))
        )
    assert f"{names[expired]} 服务期已过 3 天，仍在监测" in titles
    assert f"{names[soon]} 服务期还剩 15 天" in titles
    assert not any(names[suspended] in t for t in titles)  # 暂停的客户不提醒

    rows = client.get("/api/system/workspaces/expiring?days=30", headers=owner_headers_for_alerts).json()
    ids = [w["id"] for w in rows]
    assert expired in ids and soon in ids and suspended not in ids and later not in ids
    assert ids.index(expired) < ids.index(soon)  # 最早到期的在前


def test_webhook_address_never_reaches_logs(stub):
    """企业微信的密钥在地址的 ?key= 里、飞书的在路径里：httpx 自己的 INFO 日志会打出完整地址，必须压住。

    直接在 httpx 的日志器上挂收集器：日志最终写到哪（stdout、文件、被测试框架接管）都不影响判断。"""
    import logging

    from app.core.logging import configure_logging

    records: list[logging.LogRecord] = []
    collector = logging.Handler()
    collector.emit = records.append
    target = logging.getLogger("httpx")
    # 测试会话开头跑过 alembic 迁移，它的 fileConfig 会禁用已存在的日志器；生产进程不跑迁移，恢复成生产的样子
    was_disabled, target.disabled = target.disabled, False
    target.addHandler(collector)
    try:
        configure_logging("cli")
        alerts.send_test()
    finally:
        target.removeHandler(collector)
        target.disabled = was_disabled
    assert stub.received, "桩没收到请求，这个用例就没验到东西"
    assert not any("127.0.0.1" in r.getMessage() for r in records), [r.getMessage() for r in records]
