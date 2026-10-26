"""客户只读端的功能（G-03，M5 第 3 批）。零泄露在 tests/security/test_client_zero_leak.py。

重点是「与管理端同一个口径」：客户看到的数字必须和我们在管理端看到的一样，只是字段少。
"""

from sqlalchemy import select, update

from app.core.storage import get_storage
from app.db.models import ArticleUrl, RawAnswer
from app.db.session import system_session
from app.services import settings_store


def _setup(monitored_brand, make_user, login):
    ws, brand = monitored_brand()
    client_headers = login(make_user([("client", ws)]))
    owner_headers = login(make_user([("owner", None)], mfa=True))
    return ws, brand, client_headers, owner_headers


def test_numbers_match_admin(client, monitored_brand, make_user, login):
    ws, brand, cl, owner = _setup(monitored_brand, make_user, login)
    mine = client.get("/api/client/monitor/dashboard", headers=cl, params={"brand_id": brand}).json()
    theirs = client.get(f"/api/admin/workspaces/{ws}/brands/{brand}/monitor/dashboard", headers=owner).json()
    assert mine["answers"] == theirs["sample"]["valid"] > 0
    for name in ("mention_rate", "top1_rate", "top3_rate", "top10_rate", "negative_rate"):
        assert {k: mine[name][k] for k in ("value", "x", "n")} == {k: theirs[name][k] for k in ("value", "x", "n")}
    assert mine["avg_rank"]["value"] == theirs["avg_rank"]["value"]
    assert [p["platform_code"] for p in mine["by_platform"]] == [p["key"] for p in theirs["by_platform"]]
    assert mine["control_baseline"]["answers"] == theirs["control_baseline"]["sample"]["valid"]

    overview = client.get("/api/client/overview", headers=cl, params={"brand_id": brand}).json()
    assert overview["platforms"] == 2 and overview["questions"] == 2  # 对照组问题不算客户的问题
    assert overview["mention_rate"]["x"] == mine["mention_rate"]["x"] and len(overview["trend"]) == 30
    me = client.get("/api/client/me", headers=cl).json()
    assert [b["id"] for b in me["brands"]] == [brand]


def test_answers_list_and_detail(client, monitored_brand, make_user, login):
    _, brand, cl, _ = _setup(monitored_brand, make_user, login)
    page = client.get("/api/client/monitor/answers", headers=cl, params={"brand_id": brand}).json()
    assert page["total"] == 4  # 2 个核心层问题 × 2 个平台；对照组不在
    assert {q["text"] for q in page["questions"]} == {"蛋白粉怎么选", "新手增肌吃什么"}
    mentioned = client.get("/api/client/monitor/answers", headers=cl,
                           params={"brand_id": brand, "mentioned": True}).json()  # fmt: skip
    assert all(i["mention_position"] is not None for i in mentioned["items"])
    one = page["items"][0]
    with system_session() as s, s.begin():
        s.execute(update(RawAnswer).where(RawAnswer.id == one["id"]).values(screenshot_oss_key="client/shot.png"))
    get_storage().put("client/shot.png", b"\x89PNG", "image/png")
    detail = client.get(f"/api/client/monitor/answers/{one['id']}", headers=cl, params={"brand_id": brand}).json()
    assert detail["question"] == one["question"] and detail["screenshot_status"] == "ready"
    assert detail["screenshot_url"] and detail["references"] and detail["highlight_own"][0] in ("乐朋塔别名", "乐朋塔")
    assert {r["owner"] for r in detail["references"]} <= {"own", "competitor", "third"}


def test_trend_breaks_hide_the_source(client, monitored_brand, make_user, login):
    _, brand, cl, _ = _setup(monitored_brand, make_user, login)
    with system_session() as s, s.begin():
        first = s.scalar(select(RawAnswer.run_date).where(RawAnswer.brand_id == brand))
    settings_store.put(settings_store.METRIC_BREAKS, {"items": [{"date": first.isoformat(), "label": "换供应商 v2"}]})
    try:
        out = client.get("/api/client/monitor/trends", headers=cl, params={"brand_id": brand}).json()
    finally:  # 共用一个库：口径变更登记是全局数据，用完清掉
        settings_store.delete(settings_store.METRIC_BREAKS)
    assert out["breaks"] and all(set(b) == {"run_date", "label"} for b in out["breaks"])
    assert "换供应商" not in str(out["breaks"])  # 登记说明是内部的，客户只看到「口径调整」


def test_competitors_and_published_articles_only(client, monitored_brand, make_user, login):
    ws, brand, cl, _ = _setup(monitored_brand, make_user, login)
    comp = client.get("/api/client/monitor/competitors", headers=cl, params={"brand_id": brand}).json()
    assert comp["answers"] == 4 and any(r["kind"] == "own" and r["name"] == "乐朋塔" for r in comp["board"])
    with system_session() as s, s.begin():
        url = "https://zhuanlan.zhihu.com/p/9"
        s.add(ArticleUrl(workspace_id=ws, brand_id=brand, url=url, url_normalized=url, title="发出去的",
                         platform_type="zhihu"))  # fmt: skip
    articles = client.get("/api/client/tracking/articles", headers=cl, params={"brand_id": brand}).json()
    assert [a["title"] for a in articles["items"]] == ["发出去的"]
    assert articles["items"][0]["citation_rate"]["n"] == articles["answers"]
