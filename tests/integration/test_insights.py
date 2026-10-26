"""E-01 四象限、E-02 检索词图谱、E-03 覆盖缺口、E-11 作品引用追踪。"""

from datetime import date

import pytest
from sqlalchemy import select

from app.db.models import AnswerReference, Question, RawAnswer
from app.db.session import system_session
from app.providers import mock
from tests.integration.test_monitoring import DAYS, seeded


@pytest.fixture(autouse=True)
def _clean_mock():
    mock.reset()
    yield
    mock.reset()


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def base(ws, bid):
    return f"/api/admin/workspaces/{ws}/brands/{bid}"


def cited_zhihu(ws) -> tuple[AnswerReference, RawAnswer]:
    with system_session() as s:
        ref = s.scalars(
            select(AnswerReference)
            .where(AnswerReference.workspace_id == ws, AnswerReference.domain == "zhuanlan.zhihu.com")
            .order_by(AnswerReference.run_date, AnswerReference.id)
        ).first()
        answer = s.scalar(select(RawAnswer).where(RawAnswer.id == ref.answer_id))
        return ref, answer


def test_quadrants_follow_owned_content(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    body = client.get(f"{base(ws, bid)}/tracking/quadrants", headers=owner).json()
    cells = {c["quadrant"]: c for c in body["overall"]}
    assert cells["not_found"]["x"] == 12 and cells["not_found"]["value"] == 1.0  # 还没有任何自有内容
    assert cells["cited_no_brand"]["action"].startswith("改写")

    client.post(
        f"{base(ws, bid)}/owned-domains",
        headers=owner,
        json={"domain": "example-brand.com", "platform_type": "official_site"},
    )
    ref, answer = cited_zhihu(ws)
    client.post(
        f"{base(ws, bid)}/tracking/articles",
        headers=owner,
        json={"url": ref.url, "title": "x", "published_at": "2026-10-01T10:00:00+08:00"},
    )
    body = client.get(f"{base(ws, bid)}/tracking/quadrants", headers=owner).json()
    cells = {c["quadrant"]: c["x"] for c in body["overall"]}
    hit = "ideal" if answer.mention_position is not None else "cited_no_brand"
    assert cells[hit] == 1 and cells["found_not_cited"] == 11 and cells["not_found"] == 0
    assert sum(r["n"] for r in body["by_platform"]) == 12
    assert sum(r["n"] for r in body["by_question"]) == 12 and len(body["by_question"]) == 2


def test_keyword_graph_and_platform_rewrites(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    body = client.get(f"{base(ws, bid)}/search-keywords/graph", headers=owner).json()
    assert body["total_answers"] == 12 and set(body["platforms"]) == {"doubao", "deepseek"}
    stats = {k["keyword"]: k for k in body["keywords"]}
    assert set(stats) == {"问题0 推荐", "问题0 对比", "问题1 推荐", "问题1 对比"}
    assert stats["问题0 推荐"]["occurrence"] == 6 and stats["问题0 推荐"]["by_platform"] == {"doubao": 3, "deepseek": 3}
    assert stats["问题0 推荐"]["questions"] == 1
    rewrite = next(r for r in body["rewrites"] if r["question"] == "问题0")
    assert set(rewrite["by_platform"]["doubao"]) == {"问题0 推荐", "问题0 对比"}


def test_keyword_gaps_cleared_by_owned_content_or_article_title(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    gaps = client.get(f"{base(ws, bid)}/search-keywords/gaps", headers=owner).json()
    assert {g["keyword"] for g in gaps["gaps"]} == {"问题0 推荐", "问题0 对比", "问题1 推荐", "问题1 对比"}
    assert gaps["covered_count"] == 0
    client.post(
        f"{base(ws, bid)}/tracking/articles",
        headers=owner,
        json={
            "url": "https://example.org/guide",
            "title": "问题0 推荐清单",
            "published_at": "2026-10-01T10:00:00+08:00",
        },
    )
    gaps = client.get(f"{base(ws, bid)}/search-keywords/gaps", headers=owner).json()
    assert "问题0 推荐" not in {g["keyword"] for g in gaps["gaps"]} and gaps["covered_count"] == 1
    client.post(
        f"{base(ws, bid)}/owned-domains",
        headers=owner,
        json={"domain": "example-brand.com", "platform_type": "official_site"},
    )
    assert client.get(f"{base(ws, bid)}/search-keywords/gaps", headers=owner).json()["gaps"] == []


def test_article_tracking_list_and_detail(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    ref, answer = cited_zhihu(ws)
    resp = client.post(
        f"{base(ws, bid)}/tracking/articles",
        headers=owner,
        json={
            "url": ref.url,
            "title": "入门蛋白粉怎么选",
            "published_at": "2026-10-15T09:00:00+08:00",
            "target_question_id": answer.question_id,
        },
    )
    tracked_id = resp.json()["id"]
    listing = client.get(f"{base(ws, bid)}/tracking/articles?days=7", headers=owner).json()
    assert listing["valid_answers"] == 12
    row = next(i for i in listing["items"] if i["id"] == tracked_id)
    assert row["stats"] == {
        "referenced": 1,
        "cited": 1,
        "cited_with_mention": int(answer.mention_position is not None),
        "valid_answers": 12,
        "citation_rate": round(1 / 12, 4),
    }
    assert row["milestones"]["first_cited"] == str(answer.run_date)
    assert row["milestones"]["days_to_referenced"] == (answer.run_date - date(2026, 10, 15)).days
    assert sum(row["daily_cited"]) == 1 and len(row["daily_cited"]) == 7

    detail = client.get(f"{base(ws, bid)}/tracking/articles/{tracked_id}?days=7", headers=owner).json()
    assert detail["quadrant_scope"] == "target_question"
    hit = "ideal" if answer.mention_position is not None else "cited_no_brand"
    assert detail["quadrants"][hit] == 1 and detail["quadrants"]["not_found"] == 5  # 目标问题共 6 条回答
    assert sum(p["valid_answers"] for p in detail["daily"]) == 12
    assert [p["platform_code"] for p in detail["by_platform"]] == [answer.platform_code]
    assert detail["recent"][0]["answer_id"] == answer.id
    with system_session() as s:
        assert (
            s.scalar(select(Question.text).where(Question.id == answer.question_id)) == detail["recent"][0]["question"]
        )
    assert DAYS[0] <= answer.run_date <= DAYS[-1]
