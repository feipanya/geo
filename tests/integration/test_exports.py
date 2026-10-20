"""导出限流与审计（G-05，M5 第 6 批）：owner 不限、运营 / 审核员与客户每个业务日有上限，计数就是审计日志；
审计日志页的查询与 CSV 导出。"""

import threading
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.errors import TooManyRequests
from app.db.models import Article, AuditLog
from app.db.session import system_session
from app.services import exports, settings_store
from app.services.audit import Actor
from tests.conftest import MONITOR_RUN
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture

pytestmark = pytest.mark.usefixtures("prompts_synced")


@pytest.fixture(autouse=True)
def _limits():
    before = settings_store.get(exports.KEY)
    settings_store.put(exports.KEY, {"operator": 2, "client": 1})
    yield
    if before is None:  # 共用一个库：全局设置用完恢复原样
        settings_store.delete(exports.KEY)
    else:
        settings_store.put(exports.KEY, before)


@pytest.fixture
def world(client, monitored_brand, make_user, login):
    ws, brand = monitored_brand()
    owner = login(make_user([("owner", None)], mfa=True))
    op_user = make_user([("operator", ws)])
    base = f"/api/admin/workspaces/{ws}/brands/{brand}"
    period = {"period_start": (MONITOR_RUN - timedelta(days=6)).isoformat(), "period_end": MONITOR_RUN.isoformat()}
    rid = client.post(f"{base}/reports", headers=owner, json=period).json()["report_id"]
    client.post(f"{base}/reports/{rid}/review", headers=owner)
    assert client.post(f"{base}/reports/{rid}/publish", headers=owner).status_code == 200
    with system_session() as s, s.begin():
        article = Article(workspace_id=ws, brand_id=brand, title="一篇稿子", body="正文第一段。\n\n正文第二段。",
                          status="draft")  # fmt: skip
        s.add(article)
        s.flush()
        article_id = article.id
    return {"ws": ws, "brand": brand, "base": base, "rid": rid, "article": article_id, "owner": owner,
            "op_user": op_user, "op": login(op_user), "cl": login(make_user([("client", ws)]))}  # fmt: skip


def test_limits_by_account_type_and_counted_in_audit_log(client, world):
    dl = f"{world['base']}/reports/{world['rid']}/download"
    docx = f"{world['base']}/articles/{world['article']}/export"
    assert client.get(dl, headers=world["op"]).status_code == 200
    assert client.get(docx, headers=world["op"], params={"format": "markdown"}).status_code == 200  # 复制用的文本不算
    assert client.get(docx, headers=world["op"], params={"format": "docx"}).status_code == 200
    r = client.get(dl, headers=world["op"])
    assert r.status_code == 429 and r.json()["code"] == "EXPORT_LIMIT" and "2 次" in r.json()["message"]
    assert client.get(docx, headers=world["op"], params={"format": "docx"}).status_code == 429  # 各种导出合起来算
    for _ in range(3):
        assert client.get(dl, headers=world["owner"]).status_code == 200  # owner 不限

    q = {"brand_id": world["brand"]}
    assert client.get(f"/api/client/reports/{world['rid']}/download", headers=world["cl"], params=q).status_code == 200
    r = client.get(f"/api/client/reports/{world['rid']}/download", headers=world["cl"], params=q)
    assert r.status_code == 429 and r.json()["code"] == "EXPORT_LIMIT"
    assert (
        client.get(f"/api/client/reports/{world['rid']}", headers=world["cl"], params=q).status_code == 200
    )  # 在线看不限

    with system_session() as s:
        rows = s.execute(select(AuditLog.user_id, AuditLog.detail).where(
            AuditLog.action == "export", AuditLog.workspace_id == world["ws"])).all()  # fmt: skip
    kinds = sorted(d["kind"] for uid, d in rows if uid == world["op_user"].id)
    assert kinds == ["article_docx", "report_pptx"]  # 超限的没有导出，也不记
    assert sum(1 for _, d in rows if d["kind"] == "report_pptx") == 1 + 3 + 1  # 运营 1、owner 3（照样记）、客户 1


def test_limits_are_editable_by_owner_only(client, world):
    assert client.get("/api/system/export-limits", headers=world["owner"]).json() == {"operator": 2, "client": 1}
    r = client.put("/api/system/export-limits", headers=world["owner"], json={"operator": 3, "client": 0})
    assert r.json() == {"operator": 3, "client": 0}
    q = {"brand_id": world["brand"]}
    r = client.get(f"/api/client/reports/{world['rid']}/download", headers=world["cl"], params=q)
    assert r.status_code == 429  # 0 = 不许导出
    assert (
        client.put("/api/system/export-limits", headers=world["op"], json={"operator": 99, "client": 99}).status_code
        == 403
    )
    assert client.put("/api/system/export-limits", headers=world["owner"],
                      json={"operator": -1, "client": 1}).status_code == 400  # 请求体校验不过：400  # fmt: skip


def test_concurrent_exports_cannot_exceed_the_limit(make_workspace, make_user):
    """检查与写审计在同一个事务里、按账号加咨询锁：并发的导出不会一起越过上限。
    竞争窗口很窄，单轮未必撞得上：跑几轮、每轮一个新账号，去掉锁时几乎必然有一轮超额（反向验证过）。"""
    ws = make_workspace()
    for _ in range(6):
        user = make_user([("operator", ws)])
        actor = Actor(user_id=user.id, email=user.email)
        ok, refused, lock = [], [], threading.Lock()
        barrier = threading.Barrier(12)

        def one(actor=actor, ok=ok, refused=refused, lock=lock, barrier=barrier):
            barrier.wait()
            try:
                exports.consume(actor, user_type="internal", is_owner=False, kind="report_pptx")
                with lock:
                    ok.append(1)
            except TooManyRequests:
                with lock:
                    refused.append(1)

        threads = [threading.Thread(target=one) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert (len(ok), len(refused)) == (2, 10)


def test_audit_log_search_and_csv_export(client, world):
    dl = f"{world['base']}/reports/{world['rid']}/download"
    client.get(dl, headers=world["op"])
    page = client.get("/api/system/audit-logs", headers=world["owner"],
                      params={"action": "export", "email": world["op_user"].email[:8]}).json()  # fmt: skip
    assert page["total"] >= 1 and "export" in page["actions"]
    item = next(i for i in page["items"] if i["user_email"] == world["op_user"].email)
    assert item["workspace_id"] == world["ws"] and item["workspace_name"] and item["detail"]["kind"] == "report_pptx"
    mine = client.get("/api/system/audit-logs", headers=world["owner"],
                      params={"workspace_id": world["ws"], "action": "report_publish"}).json()  # fmt: skip
    assert mine["total"] == 1

    r = client.get("/api/system/audit-logs/export", headers=world["owner"], params={"workspace_id": world["ws"]})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    text = r.content.decode("utf-8")
    assert text.startswith("\ufeff时间（北京时间）,操作,账号")  # 带 BOM：Excel 直接打开不乱码
    assert world["op_user"].email in text and "report_publish" in text
    with system_session() as s:
        kind = AuditLog.detail["kind"].astext
        q = select(kind).where(AuditLog.action == "export", AuditLog.object_type == "audit_log")
        kinds = list(s.scalars(q))
    assert "audit_csv" in kinds  # 导出审计日志本身也记一次
    r = client.get(
        "/api/system/audit-logs", headers=world["owner"], params={"start": "2026-10-20", "end": "2026-10-01"}
    )
    assert r.status_code == 422 and r.json()["code"] == "BAD_PERIOD"
    assert client.get("/api/system/audit-logs", headers=world["op"]).status_code == 403
