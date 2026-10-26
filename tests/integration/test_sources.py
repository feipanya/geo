"""B-19 信源三色（入库即判定、清单变化后重算历史）与 F-18 外部文章登记。"""

from collections import Counter

import pytest
from sqlalchemy import select

from app.db.models import AnswerReference, Article, Question
from app.db.session import system_session
from app.providers import mock
from tests.integration.test_pipeline import make_brand, run_to_completion


@pytest.fixture(autouse=True)
def _clean_mock():
    mock.reset()
    yield
    mock.reset()


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def refs(ws) -> list[AnswerReference]:
    with system_session() as s:
        return list(s.scalars(select(AnswerReference).where(AnswerReference.workspace_id == ws)))


def owner_types(ws) -> Counter:
    return Counter((r.domain, r.owner_type) for r in refs(ws))


def base(ws, bid):
    return f"/api/admin/workspaces/{ws}/brands/{bid}"


def test_classified_at_ingest(client, make_workspace, owner):
    ws, bid = make_brand(make_workspace, questions=2)
    assert (
        client.post(
            f"{base(ws, bid)}/owned-domains",
            headers=owner,
            json={"domain": "example-brand.com", "platform_type": "official_site"},
        ).status_code
        == 201
    )
    run_to_completion(ws)
    types = {r.domain: r.owner_type for r in refs(ws)}
    assert types["example-brand.com"] == "own"
    assert types["zhuanlan.zhihu.com"] == "third" and all(t is not None for t in types.values())


def test_list_changes_reclassify_history(client, make_workspace, owner):
    ws, bid = make_brand(make_workspace, questions=2)
    run_to_completion(ws)
    answers = len({r.answer_id for r in refs(ws)})
    assert {t for _, t in owner_types(ws)} == {"third"}

    domain = client.post(
        f"{base(ws, bid)}/owned-domains",
        headers=owner,
        json={"domain": "https://www.example-brand.com/about", "platform_type": "official_site"},
    )
    assert owner_types(ws)[("example-brand.com", "own")] == answers

    comp = client.post(
        f"{base(ws, bid)}/competitors", headers=owner, json={"name": "竞品乙", "domains": ["xiaohongshu.com"]}
    )
    assert owner_types(ws)[("xiaohongshu.com", "competitor")] == answers

    client.patch(f"{base(ws, bid)}/competitors/{comp.json()['id']}", headers=owner, json={"domains": []})
    assert owner_types(ws)[("xiaohongshu.com", "third")] == answers

    client.delete(f"{base(ws, bid)}/owned-domains/{domain.json()['id']}", headers=owner)
    assert owner_types(ws)[("example-brand.com", "third")] == answers


def test_external_article_matches_past_citations(client, make_workspace, owner):
    ws, bid = make_brand(make_workspace, questions=1)
    run_to_completion(ws)
    target = next(r for r in refs(ws) if r.domain == "zhuanlan.zhihu.com")
    with system_session() as s:
        qid = s.scalar(select(Question.id).where(Question.brand_id == bid))
    resp = client.post(
        f"{base(ws, bid)}/tracking/articles",
        headers=owner,
        json={
            "url": target.url,
            "title": "入门蛋白粉怎么选",
            "published_at": "2026-10-01T10:00:00+08:00",
            "target_question_id": qid,
            "platform_type": "zhihu",
        },
    )
    assert resp.status_code == 201, resp.text
    tracked = resp.json()
    assert tracked["url_normalized"] == target.url_normalized and tracked["target_question_id"] == qid
    matched = [r for r in refs(ws) if r.url_normalized == target.url_normalized]
    assert matched and all(r.owner_type == "own" and r.matched_article_id == tracked["article_id"] for r in matched)

    dup = client.post(
        f"{base(ws, bid)}/tracking/articles",
        headers=owner,
        json={"url": target.url + "&utm_source=x", "title": "重复", "published_at": "2026-10-01T10:00:00+08:00"},
    )
    assert dup.status_code == 409  # 规范化后是同一篇

    patched = client.patch(
        f"{base(ws, bid)}/tracking/articles/{tracked['id']}",
        headers=owner,
        json={"title": "新标题", "target_question_id": None},
    )
    assert patched.json()["title"] == "新标题" and patched.json()["target_question_id"] is None

    assert client.delete(f"{base(ws, bid)}/tracking/articles/{tracked['id']}", headers=owner).status_code == 204
    assert all(
        r.owner_type == "third" and r.matched_article_id is None
        for r in refs(ws)
        if r.url_normalized == target.url_normalized
    )
    with system_session() as s:
        assert s.get(Article, tracked["article_id"]).deleted_at is not None


def test_register_validations(client, make_workspace, owner):
    ws, bid = make_brand(make_workspace, questions=1)
    _, other_bid = make_brand(make_workspace, questions=1)
    with system_session() as s:
        foreign_q = s.scalar(select(Question.id).where(Question.brand_id == other_bid))
    url = f"{base(ws, bid)}/tracking/articles"
    ok = {"url": "https://zhuanlan.zhihu.com/p/1", "title": "t", "published_at": "2026-10-01T10:00:00+08:00"}
    assert client.post(url, headers=owner, json={**ok, "url": "https://b23.tv/abc"}).json()["code"] == "SHORT_LINK"
    assert client.post(url, headers=owner, json={**ok, "published_at": "2026-10-01T10:00:00"}).status_code == 422
    assert client.post(url, headers=owner, json={**ok, "target_question_id": foreign_q}).status_code == 422
    assert client.post(url, headers=owner, json=ok).status_code == 201
