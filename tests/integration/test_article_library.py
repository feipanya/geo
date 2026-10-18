"""F-16：文章库按效果排序——被引次数 → 带来的提及变化 → 收录滞后期；一篇多个链接时相加 / 取最短；所属象限。"""

from datetime import date

import pytest
from sqlalchemy import delete

from app.core.timeutil import utcnow
from app.db.models import Article, CostRecord
from app.db.session import system_session
from app.providers import mock
from tests.integration.test_insights import base, cited_zhihu
from tests.integration.test_monitoring import seeded


@pytest.fixture(autouse=True)
def _clean_mock():
    mock.reset()
    yield
    mock.reset()


@pytest.fixture
def seeded_ws(make_workspace):
    """监测造数的日期是固定的（DAYS），对账测试按日期汇总全部客户的成本：用完把这个客户的成本记录清掉。"""
    ws, bid = seeded(make_workspace)
    yield ws, bid
    with system_session() as s, s.begin():
        s.execute(delete(CostRecord).where(CostRecord.workspace_id == ws))


def _published(client, headers, ws, bid, title: str, url: str, account: int) -> int:
    with system_session() as s, s.begin():
        a = Article(workspace_id=ws, brand_id=bid, title=title, body="正文", status="approved", source_type="manual")
        s.add(a)
        s.flush()
        article_id = a.id
    body = {"article_id": article_id, "account_id": account, "scheduled_at": utcnow().isoformat()}
    plan = client.post(f"{base(ws, bid)}/publish-plans", headers=headers, json=body)
    r = client.post(f"{base(ws, bid)}/publish-plans/{plan.json()['id']}/complete", headers=headers,
                    json={"url": url, "published_at": "2026-10-16T09:00:00+08:00"})  # fmt: skip
    assert r.status_code == 200, r.text
    return article_id


def test_library_sorted_by_effect(client, seeded_ws, make_user, login):
    ws, bid = seeded_ws
    op = login(make_user([("operator", ws)]))
    ref, answer = cited_zhihu(ws)
    body = {"platform_type": "zhihu", "account_name": "官方号", "min_interval_minutes": 0}
    acc = client.post(f"{base(ws, bid)}/publish-accounts", headers=op, json=body).json()["id"]
    hit = _published(client, op, ws, bid, "被引用的", ref.url, acc)  # 先发：按更新时间它排在后面
    quiet = _published(client, op, ws, bid, "没人引用的", "https://www.example.com/nobody-cites", acc)
    with system_session() as s, s.begin():
        draft = Article(workspace_id=ws, brand_id=bid, title="草稿", body="正文", status="draft")
        s.add(draft)

    default = client.get(f"{base(ws, bid)}/articles", headers=op).json()
    assert len(default) == 3 and all(x["effect"] is None for x in default)  # 默认按更新时间，不算效果
    assert [x["id"] for x in default if x["id"] in (hit, quiet)] == [quiet, hit]
    rows = client.get(f"{base(ws, bid)}/articles", headers=op, params={"sort": "effect"}).json()
    assert [x["id"] for x in rows] == [hit, quiet]  # 只列已发布的，被引用的在前
    e = rows[0]["effect"]
    assert e["cited"] == 1 and e["referenced"] == 1 and e["urls"] == 1 and e["published"] == "2026-10-16"
    assert e["days_to_cited"] == (answer.run_date - date(2026, 10, 16)).days
    assert e["quadrant"] == ("ideal" if answer.mention_position is not None else "cited_no_brand")
    assert rows[1]["effect"]["cited"] == 0 and rows[1]["effect"]["quadrant"] == "not_found"
    assert "net_change_pp" in e and e["confidence"] in ("high", "medium", "low")
