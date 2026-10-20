"""M3 第 6 批：检索词改写模式（E-02）、校正准确率趋势（E-15）、跨客户校正队列（E-14）。"""

from datetime import timedelta

import pytest
from sqlalchemy import update

from app.core.timeutil import biz_date
from app.db.models import RawAnswer, Workspace
from app.db.session import system_session
from tests.integration.test_monitoring import DAYS, raw, seeded
from tests.integration.test_pipeline import make_brand, run_to_completion

FILLED = ["mention_position", "mention_context", "sentiment"]


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def base(ws, bid):
    return f"/api/admin/workspaces/{ws}/brands/{bid}"


def test_keyword_graph_has_rewrite_patterns(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    body = client.get(f"{base(ws, bid)}/search-keywords/graph?end={DAYS[-1]}&days=7", headers=owner).json()
    assert {"ranking", "compare", "year", "own_brand", "verbatim"} <= {p["key"] for p in body["patterns"]}
    pats = {p["platform_code"]: p for p in body["platform_patterns"]}
    assert set(pats) == {"doubao", "deepseek"}
    for p in pats.values():  # Mock 每条回答两个检索词：「问题n 推荐」「问题n 对比」
        assert p["keywords"] == 2 * p["answers"] == 12 and p["avg_per_answer"] == 2.0
        assert p["counts"]["ranking"] == p["counts"]["compare"] == 6
    assert body["insights"] == []  # 两个平台改写习惯一样，不硬凑结论
    for r in body["rewrites"]:
        assert r["union"] == 2 and len(r["shared"]) == 2  # 两个平台用的是同一组词


def test_accuracy_trend_by_week_and_judge(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    rows = [r for r in raw(ws) if r.run_date == DAYS[-1] and r.platform_code == "doubao"]
    first, second = rows[0], rows[1]
    with system_session() as s, s.begin():  # 第二条当作本地模型补算的判定（B-04）
        s.execute(update(RawAnswer).where(RawAnswer.id == second.id, RawAnswer.run_date == second.run_date)
                  .values(llm_filled=FILLED))  # fmt: skip
    url = f"{base(ws, bid)}/monitor/answers"
    flipped = None if first.mention_position else 1
    client.post(f"{url}/{first.id}/correct", headers=owner, json={"field": "mention_position", "value": flipped})
    client.post(f"{url}/{second.id}/correct", headers=owner,
                json={"field": "mention_position", "value": second.mention_position})  # fmt: skip
    body = client.get(f"{base(ws, bid)}/monitor/corrections/accuracy-trend?weeks=12", headers=owner).json()
    week = str(DAYS[-1] - timedelta(days=DAYS[-1].weekday()))
    assert len(body["weeks"]) == 12 and week in body["weeks"]
    rows_by = {(r["platform_code"], r["judge"]): {c["week"]: c for c in r["weeks"]} for r in body["rows"]}
    assert rows_by[("doubao", "provider")][week] == {"week": week, "reviewed": 1, "changed": 1, "accuracy": 0.0}
    assert rows_by[("doubao", "llm")][week] == {"week": week, "reviewed": 1, "changed": 0, "accuracy": 1.0}
    other = next(w for w in body["weeks"] if w != week)
    assert rows_by[("doubao", "provider")][other]["accuracy"] is None  # 没抽检的周不是 0%

    sentiment = client.get(f"{base(ws, bid)}/monitor/corrections/accuracy-trend?field=sentiment", headers=owner)
    assert sentiment.json()["rows"] == []


def test_cross_client_queue(client, make_workspace, owner):
    today = biz_date()  # 跨客户队列没有品牌上下文，按今天往前抽
    ws, bid = make_brand(make_workspace, questions=2)
    other, _ = make_brand(make_workspace, questions=2)
    for w in (ws, other):
        run_to_completion(w, run_date=today)
    q = "/api/system/corrections/queue?days=7&size=100"
    # 队列是从全部客户近 7 天没看过的回答里随机抽 100 条；共用的测试库里前面的用例也有今天的回答，
    # 一次抽样不一定抽到这两个客户（偶发失败）。每次抽样相互独立，抽到两个客户都出现为止
    for _ in range(30):
        before = client.get(q, headers=owner).json()
        mine = [it for it in before["items"] if it["workspace_id"] in (ws, other)]
        if {it["workspace_id"] for it in mine} == {ws, other}:
            break
    else:
        pytest.fail(f"抽样 30 次都没同时抽到这两个客户（未看过的回答共 {before['unreviewed_total']} 条）")
    assert mine and all(it["highlight_own"] == ["Lebonta", "乐朋塔"] for it in mine)  # 长词在前
    assert all(it["brand_name"] == "乐朋塔" and it["workspace_name"] for it in mine)
    target = next(it for it in mine if it["workspace_id"] == ws)
    resp = client.post(f"{base(ws, target['brand_id'])}/monitor/answers/{target['id']}/correct", headers=owner,
                       json={"field": "sentiment", "value": target["sentiment"]})  # fmt: skip
    assert resp.status_code == 200  # 跨客户队列里的条目照样走品牌下的校正端点
    after = client.get(q, headers=owner).json()
    assert after["unreviewed_total"] == before["unreviewed_total"] - 1
    with system_session() as s, s.begin():
        s.get(Workspace, other).status = "terminated"  # 已终止的客户不再花人力抽检
    ended = client.get(q, headers=owner).json()
    assert ended["unreviewed_total"] == after["unreviewed_total"] - 4  # 2 个问题 × 2 个平台
    assert not [it for it in ended["items"] if it["workspace_id"] == other]
