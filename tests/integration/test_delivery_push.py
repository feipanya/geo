"""客户推送渠道与定时起草（G-06，M5 第 6 批）。

推送用本地 HTTP 桩接真实请求（不 mock httpx）：发布后推一次、按返回体的错误码判定成败、内容只有标题 / 摘要 /
登录链接；渠道地址加密存、接口不回显、只收官方域名。定时起草：最近一个完整周期、只起草不发布、重复跑不多起草。
"""

import json
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from app.cli import main as cli_main
from app.db.models import AlertLog, AuditLog, DeliverySetting, Report, Workspace
from app.db.session import system_session
from app.services import reports, security
from app.tasks.content import generate_report
from tests.conftest import MONITOR_RUN
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture

pytestmark = pytest.mark.usefixtures("prompts_synced")
WECOM = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=client-secret-key-123"


@pytest.fixture
def stub():
    """企业微信、飞书各一个路径，回复可按路径改：模拟「HTTP 200 但错误码非 0」。"""
    state = SimpleNamespace(received=[], replies={"/wecom": {"errcode": 0, "errmsg": "ok"}, "/feishu": {"code": 0}})

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.received.append({"path": self.path, "body": body})
            data = json.dumps(state.replies[self.path]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.base = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
    server.server_close()


def _channels(ws: int, *, wecom: str | None = None, feishu: str | None = None, secret: str | None = None) -> None:
    """直接写加密后的地址：接口只收官方域名，测试要指向本地桩。"""
    enc = lambda v: security.encrypt_secret(v) if v else None  # noqa: E731
    with system_session() as s, s.begin():
        row = s.get(DeliverySetting, ws) or DeliverySetting(workspace_id=ws, report_cycle="off")
        row.wecom_webhook_enc, row.feishu_webhook_enc, row.feishu_secret_enc = enc(wecom), enc(feishu), enc(secret)
        s.add(row)


@pytest.fixture
def world(client, monitored_brand, make_user, login):
    ws, brand = monitored_brand()
    owner = login(make_user([("owner", None)], mfa=True))
    base = f"/api/admin/workspaces/{ws}/brands/{brand}/reports"
    period = {"period_start": (MONITOR_RUN - timedelta(days=6)).isoformat(), "period_end": MONITOR_RUN.isoformat()}
    rid = client.post(base, headers=owner, json=period).json()["report_id"]
    client.post(f"{base}/{rid}/review", headers=owner)
    return {"ws": ws, "brand": brand, "base": base, "rid": rid, "owner": owner,
            "op": login(make_user([("operator", ws)]))}  # fmt: skip


def test_push_settings_are_encrypted_validated_and_never_echoed(client, world):
    url = f"/api/system/workspaces/{world['ws']}/delivery/push"
    body = {"wecom_webhook": WECOM, "push_emails": ["a@example.com"], "report_cycle": "weekly",
            "feishu_secret": "sign-secret"}  # fmt: skip
    r = client.put(url, headers=world["owner"], json=body)
    assert r.status_code == 200 and "client-secret-key-123" not in r.text and "sign-secret" not in r.text
    row = next(o for o in r.json()["overrides"] if o["workspace_id"] == world["ws"])
    assert (row["wecom"], row["feishu"], row["feishu_signed"]) == (True, False, True)
    assert row["report_cycle"] == "weekly" and row["push_emails"] == ["a@example.com"]
    with system_session() as s:
        stored = s.get(DeliverySetting, world["ws"])
        assert "client-secret-key-123" not in stored.wecom_webhook_enc  # 加密存
        assert security.decrypt_secret(stored.wecom_webhook_enc) == WECOM
        q = select(AuditLog.detail).where(AuditLog.object_type == "delivery_push", AuditLog.workspace_id == world["ws"])
        details = list(s.scalars(q))
    assert details and "client-secret-key-123" not in json.dumps(details)  # 审计只记配没配
    # 不传 = 不改；空串 = 清掉
    r = client.put(url, headers=world["owner"], json={"report_cycle": "monthly"})
    assert next(o for o in r.json()["overrides"] if o["workspace_id"] == world["ws"])["wecom"] is True
    r = client.put(url, headers=world["owner"], json={"wecom_webhook": ""})
    assert next(o for o in r.json()["overrides"] if o["workspace_id"] == world["ws"])["wecom"] is False

    for body, code in [({"wecom_webhook": "https://evil.example.com/hook"}, "BAD_WEBHOOK"),
                       ({"wecom_webhook": "http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x"}, "BAD_WEBHOOK"),
                       ({"feishu_webhook": "https://open.feishu.cn.evil.com/hook"}, "BAD_WEBHOOK"),
                       ({"push_emails": ["不是邮箱"]}, "BAD_EMAIL")]:  # fmt: skip
        r = client.put(url, headers=world["owner"], json=body)
        assert r.status_code == 422 and r.json()["code"] == code, body
    assert client.put(url, headers=world["op"], json={"report_cycle": "weekly"}).status_code == 403


def test_publish_pushes_title_summary_and_login_link(client, world, stub):
    _channels(world["ws"], wecom=f"{stub.base}/wecom", feishu=f"{stub.base}/feishu", secret="sign-secret")
    stub.replies["/feishu"] = {"code": 19021, "msg": "sign match fail or timestamp is not within one hour"}
    d = client.post(f"{world['base']}/{world['rid']}/publish", headers=world["owner"]).json()
    assert d["status"] == "published"
    push = d["push"]
    assert push["channels_configured"] and push["pushed_at"]  # 至少一个渠道成功
    assert push["result"]["wecom"]["ok"] is True
    assert (
        push["result"]["feishu"]["ok"] is False and push["result"]["feishu"]["errcode"] == 19021
    )  # HTTP 200 照样算失败
    assert "127.0.0.1" not in json.dumps(push)  # 结果里没有地址

    wecom = next(x for x in stub.received if x["path"] == "/wecom")["body"]
    text = wecom["text"]["content"]
    assert text.startswith("【AI 搜索可见度】") and "本期结论" in text  # 交付品牌（没设置时是中性名称）
    assert f"https://geo.example.com/c/login?next=/reports/{world['rid']}" in text  # 要登录才能看，不发免登录链接
    assert "GEO" not in text and "token" not in text.lower()
    feishu = next(x for x in stub.received if x["path"] == "/feishu")["body"]
    assert {"timestamp", "sign"} <= set(feishu)  # 配了签名密钥就带签名

    # 重推：只给 owner；撤回不推
    stub.replies["/feishu"] = {"code": 0}
    assert client.post(f"{world['base']}/{world['rid']}/send", headers=world["op"]).status_code == 403
    assert client.post(f"{world['base']}/{world['rid']}/send", headers=world["owner"]).status_code == 202
    d = client.get(f"{world['base']}/{world['rid']}", headers=world["owner"]).json()
    assert d["push"]["result"]["feishu"]["ok"] is True
    sent = len(stub.received)
    client.post(f"{world['base']}/{world['rid']}/withdraw", headers=world["owner"])
    assert len(stub.received) == sent
    r = client.post(f"{world['base']}/{world['rid']}/send", headers=world["owner"])
    assert r.status_code == 409 and r.json()["code"] == "NOT_PUBLISHED"
    with system_session() as s:
        q = select(AuditLog.detail).where(AuditLog.action == "report_push", AuditLog.object_id == str(world["rid"]))
        pushes = s.scalars(q.order_by(AuditLog.id)).all()
    assert pushes == [{"wecom": True, "feishu": False}, {"wecom": True, "feishu": True}]


def test_no_channel_means_no_push(client, world):
    d = client.post(f"{world['base']}/{world['rid']}/publish", headers=world["owner"]).json()
    assert d["push"] == {"channels_configured": False, "pushed_at": None, "result": None}
    r = client.post(f"{world['base']}/{world['rid']}/send", headers=world["owner"])
    assert r.status_code == 409 and r.json()["code"] == "NO_CHANNEL"


def test_push_test_message(client, world, stub):
    url = f"/api/system/workspaces/{world['ws']}/delivery/push-test"
    assert client.post(url, headers=world["owner"]).json() == {"none": {"ok": False, "status": None, "errcode": None,
                                                                       "errmsg": None, "error": "还没有配置推送渠道",
                                                                       "recipients": None}}  # fmt: skip
    _channels(world["ws"], wecom=f"{stub.base}/wecom")
    stub.replies["/wecom"] = {"errcode": 93000, "errmsg": "invalid webhook url"}
    r = client.post(url, headers=world["owner"]).json()
    assert r["wecom"]["ok"] is False and r["wecom"]["errcode"] == 93000
    assert "测试消息" in stub.received[-1]["body"]["text"]["content"]
    assert client.post(f"/api/system/workspaces/{world['ws'] + 100_000}/delivery/push-test",
                       headers=world["owner"]).status_code == 404  # fmt: skip


# ---- 定时起草 -------------------------------------------------------------------------------


def test_due_period():
    assert reports.due_period("weekly", date(2026, 10, 19)) == (date(2026, 10, 12), date(2026, 10, 18))  # 周一
    assert reports.due_period("weekly", date(2026, 10, 25)) == (date(2026, 10, 12), date(2026, 10, 18))  # 周日
    assert reports.due_period("monthly", date(2026, 11, 1)) == (date(2026, 10, 1), date(2026, 10, 31))
    assert reports.due_period("monthly", date(2026, 1, 15)) == (date(2025, 12, 1), date(2025, 12, 31))


def test_schedule_drafts_once_per_period_and_never_publishes(client, monitored_brand, make_user, login, monkeypatch):
    ws, brand = monitored_brand()
    owner = login(make_user([("owner", None)], mfa=True))
    client.put(f"/api/system/workspaces/{ws}/delivery/push", headers=owner, json={"report_cycle": "weekly"})

    def mine(items):  # 共用一个库：只看这个客户的
        return [x for x in items if x.workspace_id == ws]

    monkeypatch.setattr(reports, "biz_date", lambda: date(2026, 10, 20))  # 上周 = 10-12 至 10-18，有 10-12 的数据
    with system_session() as s, s.begin():
        s.execute(delete(AlertLog).where(AlertLog.workspace_id == ws))
    assert cli_main(["schedule-reports"]) == 0
    with system_session() as s:
        rows = s.scalars(select(Report).where(Report.brand_id == brand)).all()
        alert = s.scalar(select(AlertLog).where(AlertLog.workspace_id == ws, AlertLog.title.like("复盘报告待审阅%")))
    assert [(r.origin, r.status, r.period_start, r.period_end) for r in rows] == [
        ("scheduled", "draft", date(2026, 10, 12), date(2026, 10, 18))
    ]  # 只起草，不发布
    assert alert is not None and alert.level == "low" and "不会发给客户" in alert.message

    assert mine(reports.schedule_due()) == []  # 同一天再跑：已经有了就跳过
    with system_session() as s, s.begin():
        s.get(Report, rows[0].id).status = "failed"
    again = mine(reports.schedule_due())  # 失败的不算：补起草一个新版本
    assert [(x.workspace_id, len(x.started)) for x in again] == [(ws, 1)]
    for _, started in again[0].started:
        generate_report.delay(started.job_id, ws, started.report_id)

    with system_session() as s, s.begin():
        s.get(Workspace, ws).status = "suspended"  # 暂停的客户不起草（不花模型费）
        s.execute(delete(Report).where(Report.brand_id == brand))
    assert mine(reports.schedule_due()) == []
    with system_session() as s, s.begin():
        s.get(Workspace, ws).status = "active"
    monkeypatch.setattr(reports, "biz_date", lambda: date(2026, 9, 3))  # 上周没有数据的品牌不起草
    assert mine(reports.schedule_due()) == []
    with system_session() as s, s.begin():
        s.execute(delete(AlertLog).where(AlertLog.workspace_id == ws))
        s.get(DeliverySetting, ws).report_cycle = "off"  # 共用一个库：别让后面的用例跑出这个客户的定时起草
