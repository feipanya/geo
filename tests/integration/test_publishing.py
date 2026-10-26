"""F-12 – F-15：发布账号与节奏限流、排期（多账号、改期、取消）、回填链接即进引用追踪、到期提醒与总览待办。"""

from datetime import datetime, time, timedelta

import pytest

from app.core.timeutil import BIZ_TZ, biz_date, utcnow
from app.db.models import Article, PublishPlan
from app.db.session import system_session
from app.services import alerts, publishing


def _article(ctx, title: str, status: str = "approved") -> int:
    with system_session() as s, s.begin():
        a = Article(workspace_id=ctx["ws"], brand_id=ctx["brand"], title=title, body="正文", status=status,
                    source_type="manual")  # fmt: skip
        s.add(a)
        s.flush()
        return a.id


def _status(article_id: int) -> str:
    with system_session() as s:
        return s.get(Article, article_id).status


def _account(client, ctx, **body) -> int:
    body = {"platform_type": "zhihu", "account_name": "乐朋塔官方", **body}
    r = client.post(f"{ctx['base']}/publish-accounts", headers=ctx["op"], json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _at(days: int, hh: int, mm: int = 0) -> str:
    """北京时间某天某点（带时区的 ISO）。"""
    return datetime.combine(biz_date() + timedelta(days=days), time(hh, mm), tzinfo=BIZ_TZ).isoformat()


def _plan(client, ctx, article_id: int, account_id: int, at: str):
    return client.post(
        f"{ctx['base']}/publish-plans", headers=ctx["op"],
        json={"article_id": article_id, "account_id": account_id, "scheduled_at": at},
    )  # fmt: skip


def test_accounts_and_permissions(client, ctx):
    acc = _account(client, ctx, daily_limit=2, min_interval_minutes=90)
    dup = client.post(f"{ctx['base']}/publish-accounts", headers=ctx["op"],
                      json={"platform_type": "zhihu", "account_name": " 乐朋塔官方 "})  # fmt: skip
    assert dup.status_code == 409 and dup.json()["code"] == "DUPLICATE"
    _account(client, ctx, platform_type="wechat_mp")  # 同名不同平台可以
    for who in ("rv", "cl"):  # 审核员与客户看不到发布页
        assert client.get(f"{ctx['base']}/publish-accounts", headers=ctx[who]).status_code == 403
    rows = client.get(f"{ctx['base']}/publish-accounts", headers=ctx["op"]).json()
    assert [(r["platform_type"], r["daily_limit"], r["min_interval_minutes"]) for r in rows] == [
        ("wechat_mp", 3, 120), ("zhihu", 2, 90),
    ]  # fmt: skip

    r = client.patch(f"{ctx['base']}/publish-accounts/{acc}", headers=ctx["op"], json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    r = _plan(client, ctx, _article(ctx, "停用账号"), acc, _at(1, 9))
    assert r.status_code == 422 and r.json()["code"] == "ACCOUNT_INACTIVE"


def test_schedule_rate_limit_reschedule_cancel(client, ctx):
    acc = _account(client, ctx, daily_limit=2, min_interval_minutes=120)
    a, b, c, d = (_article(ctx, f"文章{x}") for x in "ABCD")
    r = _plan(client, ctx, a, acc, _at(1, 9))
    assert r.status_code == 201 and r.json()["status"] == "scheduled" and r.json()["due"] is False
    plan_a = r.json()["id"]
    assert _status(a) == "scheduled"

    v = client.post(f"{ctx['base']}/publish-plans/validate", headers=ctx["op"],
                    json={"article_id": b, "account_id": acc, "scheduled_at": _at(1, 10)}).json()  # fmt: skip
    assert v["ok"] is False and "只隔 60 分钟" in v["reasons"][0]
    assert [(n["id"], n["too_close"]) for n in v["nearby"]] == [(plan_a, True)]
    r = _plan(client, ctx, b, acc, _at(1, 10))  # 后端强校验，与预检同一个结论
    assert r.status_code == 409 and r.json()["code"] == "RATE_LIMIT" and r.json()["detail"]["nearby"][0]["id"] == plan_a
    plan_b = _plan(client, ctx, b, acc, _at(1, 11)).json()["id"]
    r = _plan(client, ctx, c, acc, _at(1, 20))
    assert r.status_code == 409 and "日上限 2" in r.json()["message"] and r.json()["detail"]["day_count"] == 2
    plan_c = _plan(client, ctx, c, acc, _at(2, 23, 30)).json()["id"]
    r = _plan(client, ctx, d, acc, _at(3, 0, 30))  # 跨了业务日，日上限归零，间隔照样算
    assert r.status_code == 409 and "只隔 60 分钟" in r.json()["message"] and r.json()["detail"]["day_count"] == 0

    assert _plan(client, ctx, a, acc, _at(3, 9)).json()["code"] == "DUPLICATE"  # 同一账号一篇只排一次
    other = _account(client, ctx, platform_type="wechat_mp")
    assert _plan(client, ctx, a, other, _at(1, 9)).status_code == 201  # 换个账号可以再排
    draft = _article(ctx, "草稿", status="draft")
    assert _plan(client, ctx, draft, acc, _at(3, 9)).json()["code"] == "NOT_APPROVED"
    assert _plan(client, ctx, c, other, _at(-1, 9)).json()["code"] == "PAST_TIME"
    naive = (datetime.now() + timedelta(days=3)).replace(microsecond=0).isoformat()  # noqa: DTZ005
    assert _plan(client, ctx, c, other, naive).status_code == 422

    url = f"{ctx['base']}/publish-plans/{plan_b}"
    assert client.patch(url, headers=ctx["op"], json={"scheduled_at": _at(1, 10)}).json()["code"] == "RATE_LIMIT"
    r = client.patch(url, headers=ctx["op"], json={"scheduled_at": _at(1, 13)})  # 改期时不和自己比
    assert r.status_code == 200 and datetime.fromisoformat(r.json()["scheduled_at"]) == datetime.fromisoformat(
        _at(1, 13)
    )

    cal = client.get(f"{ctx['base']}/publish-plans", headers=ctx["op"],
                     params={"from": str(biz_date()), "to": str(biz_date() + timedelta(days=2))}).json()  # fmt: skip
    assert [p["id"] for p in cal if p["account_id"] == acc] == [plan_a, plan_b, plan_c]

    assert client.post(f"{url}/cancel", headers=ctx["op"]).json()["status"] == "cancelled"
    assert _status(b) == "approved"  # 没有别的排期，退回审核通过
    assert client.post(f"{ctx['base']}/publish-plans/{plan_a}/cancel", headers=ctx["op"]).status_code == 200
    assert _status(a) == "scheduled"  # 公众号那条还在
    assert client.post(f"{url}/cancel", headers=ctx["op"]).json()["code"] == "NOT_SCHEDULED"
    assert _plan(client, ctx, b, acc, _at(1, 11)).status_code == 201  # 取消的排期不占唯一约束与限流


def test_complete_registers_article_url_for_tracking(client, ctx):
    acc = _account(client, ctx, min_interval_minutes=0)
    a, b = _article(ctx, "回填测试"), _article(ctx, "另一篇")
    now = utcnow().astimezone(BIZ_TZ).replace(microsecond=0).isoformat()
    plan = _plan(client, ctx, a, acc, now).json()
    other = _plan(client, ctx, b, acc, now).json()
    done = f"{ctx['base']}/publish-plans/{plan['id']}/complete"

    for body, code in (
        ({"url": "zhuanlan.zhihu.com/p/1"}, "BAD_URL"),
        ({"url": "https://t.cn/abc123"}, "SHORT_LINK"),
        ({"url": "https://zhuanlan.zhihu.com/p/1", "published_at": _at(1, 9)}, "FUTURE_TIME"),
    ):
        r = client.post(done, headers=ctx["op"], json=body)
        assert r.status_code == 422 and r.json()["code"] == code, body

    r = client.post(done, headers=ctx["op"], json={"url": "https://zhuanlan.zhihu.com/p/1?utm_source=wx"})
    out = r.json()
    assert r.status_code == 200 and out["status"] == "published" and out["article_url_id"] and out["executed_at"]
    assert _status(a) == "published"
    tracked = client.get(f"{ctx['base']}/tracking/articles", headers=ctx["op"]).json()["items"]
    [row] = [t for t in tracked if t["article_id"] == a]
    assert row["id"] == out["article_url_id"] and row["source"] == "system" and row["platform_type"] == "zhihu"
    assert row["title"] == "回填测试"  # 发布即进引用追踪，没有单独「填链接」的环节（F-14）

    assert client.post(done, headers=ctx["op"], json={"url": "https://zhuanlan.zhihu.com/p/2"}).status_code == 409
    r = client.post(f"{ctx['base']}/publish-plans/{other['id']}/complete", headers=ctx["op"],
                    json={"url": "https://zhuanlan.zhihu.com/p/1"})  # fmt: skip
    assert r.status_code == 409 and r.json()["code"] == "URL_TAKEN"  # 规范化后同一个链接
    assert client.post(f"{ctx['base']}/publish-plans/{plan['id']}/cancel", headers=ctx["op"]).status_code == 409


@pytest.fixture
def pushed(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "push", lambda level, title, message, channels=None, recipients=None, **_: sent.append(
        (level, title, message)) or {"test": {"ok": True}})  # fmt: skip
    return sent


def test_due_list_reminders_and_overview_todos(client, ctx, pushed):
    acc = _account(client, ctx, min_interval_minutes=0)
    on_time, late, missed = (_article(ctx, t) for t in ("到点的", "过点一天的", "提醒漏发的"))
    ids = [_plan(client, ctx, x, acc, _at(1, 9)).json()["id"] for x in (on_time, late, missed)]
    now = utcnow()
    with system_session() as s, s.begin():  # 接口不许排到过去，直接改库模拟时间流逝
        s.get(PublishPlan, ids[0]).scheduled_at = now - timedelta(minutes=5)
        s.get(PublishPlan, ids[1]).scheduled_at = now - timedelta(hours=25)
        s.get(PublishPlan, ids[1]).reminded_at = now - timedelta(hours=25)  # 到点那次已经推过
        s.get(PublishPlan, ids[2]).scheduled_at = now - timedelta(hours=30)  # 计划任务停过，一次都没推

    assert publishing.send_reminders(workspace_id=ctx["ws"]) == 3
    titles = sorted(t for _, t, _ in pushed)
    assert titles == sorted([f"排期 #{ids[0]} 到点：《到点的》", f"排期 #{ids[1]} 过点 24 小时未回填：《过点一天的》",
                             f"排期 #{ids[2]} 过点 24 小时未回填：《提醒漏发的》"])  # fmt: skip
    assert f"/w/{ctx['ws']}/b/{ctx['brand']}/publish" in pushed[0][2]
    assert publishing.send_reminders(workspace_id=ctx["ws"]) == 0  # 同一个时点只推一次
    assert (
        publishing.send_reminders(now + timedelta(hours=24, minutes=10), workspace_id=ctx["ws"]) == 1
    )  # 到点那条过了 24 小时再推一次
    assert publishing.send_reminders(now + timedelta(days=3), workspace_id=ctx["ws"]) == 0  # 之后不再推，留在待办里

    due = client.get(f"{ctx['base']}/publish-plans/due", headers=ctx["op"]).json()
    assert [(p["id"], p["due"], p["overdue"]) for p in due] == [(ids[2], True, True), (ids[1], True, True),
                                                                (ids[0], True, False)]  # fmt: skip
    r = client.patch(f"{ctx['base']}/publish-plans/{ids[0]}", headers=ctx["op"], json={"scheduled_at": _at(1, 9)})
    assert r.json()["reminded_at"] is None  # 改了时间重新提醒

    _article(ctx, "待审的", status="pending_review")
    _article(ctx, "待排的")
    over = client.get("/api/admin/overview/cross-workspace", headers=ctx["op"]).json()
    todos = {t["kind"]: t["count"] for t in over["todos"] if t["workspace_id"] == ctx["ws"]}
    assert todos == {"pending_review": 1, "to_schedule": 1, "publish_overdue": 2}
