"""D-04 看板、D-05 问答明细、D-06 趋势、E-14 校正：口径与 answer_effective 回流。"""

from datetime import date, timedelta

import pytest
from sqlalchemy import select, update

from app.db.models import MonitorConfig, Question, RawAnswer
from app.db.session import system_session
from app.providers import mock
from tests.integration.test_pipeline import make_brand, run_to_completion

D1 = date(2026, 10, 18)
DAYS = [D1, D1 + timedelta(days=1), D1 + timedelta(days=2)]


@pytest.fixture(autouse=True)
def _clean_mock():
    mock.reset()
    yield
    mock.reset()


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def add_control(ws, bid, platforms=("doubao", "deepseek")):
    with system_session() as s, s.begin():
        s.add(Question(workspace_id=ws, brand_id=bid, text="对照问题", tier="control"))
        s.add(
            MonitorConfig(
                workspace_id=ws,
                brand_id=bid,
                tier="control",
                platform_codes=list(platforms),
                mode="search",
                frequency_type="daily",
            )
        )


def seeded(make_workspace, control=False):
    ws, bid = make_brand(make_workspace, questions=2)
    if control:
        add_control(ws, bid)
    for d in DAYS:
        run_to_completion(ws, run_date=d)
        if control:
            run_to_completion(ws, run_date=d, tier="control")
    return ws, bid


def raw(ws, tier="core"):
    with system_session() as s:
        return list(
            s.scalars(
                select(RawAnswer)
                .join(Question, Question.id == RawAnswer.question_id)
                .where(RawAnswer.workspace_id == ws, Question.tier == tier)
            )
        )


def url(ws, bid, path):
    return f"/api/admin/workspaces/{ws}/brands/{bid}/monitor/{path}"


def test_dashboard_matches_raw_counts_and_excludes_control(client, make_workspace, owner):
    ws, bid = seeded(make_workspace, control=True)
    body = client.get(url(ws, bid, "dashboard"), headers=owner).json()
    rows = raw(ws)
    mentioned = [r for r in rows if r.mention_position is not None]
    assert body["window"] == {"start": str(DAYS[-1] - timedelta(days=6)), "end": str(DAYS[-1])}
    assert body["sample"] == {"valid": 12, "planned": 12, "completion": 1.0, "incomplete": False}
    assert (body["mention_rate"]["x"], body["mention_rate"]["n"]) == (len(mentioned), 12)
    assert body["avg_rank"]["value"] == round(sum(r.mention_position for r in mentioned) / len(mentioned), 2)
    assert body["top3_rate"]["x"] == sum(1 for r in mentioned if r.mention_position <= 3)
    assert body["negative_rate"]["n"] == len(mentioned)  # 情感分母是已提及
    assert body["mention_rate"]["reason"] == "no_data"  # 上一窗口没有数据
    assert sum(p["sample"]["valid"] for p in body["by_platform"]) == 12
    assert [t["key"] for t in body["by_tier"]] == ["core"]
    assert body["control_baseline"]["sample"]["valid"] == 6  # 对照组单列，不并入
    assert body["thresholds"]["min_samples"] == 30


def test_correction_flows_into_metrics_and_accuracy(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    before = client.get(url(ws, bid, "dashboard"), headers=owner).json()["mention_rate"]["x"]
    target = next(r for r in raw(ws) if r.mention_position is None)
    other = next(r for r in raw(ws) if r.mention_position is not None)
    resp = client.post(
        url(ws, bid, f"answers/{target.id}/correct"),
        headers=owner,
        json={"field": "mention_position", "value": 1, "note": "原文第一句就推荐了"},
    )
    assert resp.json() == {"answer_id": target.id, "mention_position": 1, "sentiment": None, "is_corrected": True}
    assert client.get(url(ws, bid, "dashboard"), headers=owner).json()["mention_rate"]["x"] == before + 1
    detail = client.get(url(ws, bid, f"answers/{target.id}"), headers=owner).json()
    assert detail["api_mention_position"] is None and detail["mention_position"] == 1
    assert detail["corrections"][0]["note"] == "原文第一句就推荐了"
    # 确认无误也记一条（值与原判定相同），计入准确率
    client.post(
        url(ws, bid, f"answers/{other.id}/correct"),
        headers=owner,
        json={"field": "mention_position", "value": other.mention_position},
    )
    acc = client.get(url(ws, bid, "corrections/accuracy?days=365"), headers=owner).json()
    assert sum(r["reviewed"] for r in acc) == 2 and sum(r["changed"] for r in acc) == 1
    bad = client.post(
        url(ws, bid, f"answers/{target.id}/correct"), headers=owner, json={"field": "sentiment", "value": "angry"}
    )
    assert bad.status_code == 422


def test_incomplete_when_subtasks_fail(client, make_workspace, owner):
    ws, bid = make_brand(make_workspace, questions=2)
    mock.register_scenario(f"{ws}-", mock.MockScenario(fail_platforms=frozenset({"deepseek"})))
    run_to_completion(ws, run_date=D1)
    sample = client.get(url(ws, bid, "dashboard"), headers=owner).json()["sample"]
    assert sample == {"valid": 2, "planned": 4, "completion": 0.5, "incomplete": True}


def test_trends_daily_rolling_and_provider_breaks(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    with system_session() as s, s.begin():
        s.execute(
            update(RawAnswer)
            .where(RawAnswer.workspace_id == ws, RawAnswer.run_date == DAYS[-1])
            .values(provider_version="mock-2")
        )
    body = client.get(url(ws, bid, "trends?days=7"), headers=owner).json()
    points = {p["run_date"]: p for p in body["points"]}
    assert len(points) == 7 and points[str(DAYS[0] - timedelta(days=1))]["sample"]["valid"] == 0
    last = points[str(DAYS[-1])]
    assert last["sample"]["valid"] == 4 and last["rolling_mention_rate"]["n"] == 12
    assert last["rolling_mention_rate"]["x"] == sum(points[str(d)]["mention_rate"]["x"] for d in DAYS)
    assert [b["run_date"] for b in body["breaks"]] == [str(DAYS[-1])]


def test_answer_list_filters_quadrants_and_detail(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    base = f"/api/admin/workspaces/{ws}/brands/{bid}"
    client.post(
        f"{base}/owned-domains", headers=owner, json={"domain": "example-brand.com", "platform_type": "official_site"}
    )
    page = client.get(url(ws, bid, "answers?page_size=5"), headers=owner).json()
    assert page["total"] == 12 and len(page["items"]) == 5
    assert {i["quadrant"] for i in page["items"]} == {"found_not_cited"}  # 自有站点被搜到但没被引用
    item = page["items"][0]
    assert item["refs"]["own"] == 1 and item["refs"]["own_cited"] == 0 and item["refs"]["total"] == 6

    detail = client.get(url(ws, bid, f"answers/{item['id']}"), headers=owner).json()
    cited = next(r for r in detail["references"] if r["is_cited"])
    client.post(
        f"{base}/tracking/articles",
        headers=owner,
        json={"url": cited["url"], "title": "我的文章", "published_at": "2026-10-01T10:00:00+08:00"},
    )
    detail = client.get(url(ws, bid, f"answers/{item['id']}"), headers=owner).json()
    expected = "ideal" if detail["mention_position"] is not None else "cited_no_brand"
    assert detail["quadrant"] == expected
    assert next(r for r in detail["references"] if r["url"] == cited["url"])["quadrant"] == expected
    assert "乐朋塔" in detail["highlight_own"] and "Lebonta" in detail["highlight_own"]
    assert detail["highlight_competitors"] == ["竞品甲"]
    assert detail["evidence"]["screenshot_status"] in ("pending", "ready")

    only = client.get(url(ws, bid, f"answers?quadrant={expected}"), headers=owner).json()
    assert item["id"] in {i["id"] for i in only["items"]}
    mentioned = client.get(url(ws, bid, "answers?mentioned=true&page_size=200"), headers=owner).json()
    assert all(i["mention_position"] is not None for i in mentioned["items"])
    assert client.get(url(ws, bid, "answers/999999999"), headers=owner).status_code == 404


def test_queue_samples_unreviewed_and_roles(client, make_workspace, make_user, login, owner):
    ws, bid = make_brand(make_workspace, questions=2)
    from app.core.timeutil import biz_date

    run_to_completion(ws, run_date=biz_date())
    queue = client.get(url(ws, bid, "corrections/queue?size=3"), headers=owner).json()
    assert len(queue["items"]) == 3 and queue["unreviewed_total"] == 4
    reviewer = login(make_user([("reviewer", ws)]))
    first = queue["items"][0]
    assert (
        client.post(
            url(ws, bid, f"answers/{first['id']}/correct"), headers=reviewer, json={"field": "sentiment", "value": None}
        ).status_code
        == 200
    )
    assert client.get(url(ws, bid, "corrections/queue"), headers=owner).json()["unreviewed_total"] == 3
    viewer = login(make_user([("client", ws)]))
    # 客户账号只走 /api/client（M5 第 1 批）：管理端连看板都读不到，更不能校正
    assert client.get(url(ws, bid, "dashboard"), headers=viewer).status_code == 403
    assert (
        client.post(
            url(ws, bid, f"answers/{first['id']}/correct"), headers=viewer, json={"field": "sentiment", "value": None}
        ).status_code
        == 403
    )
