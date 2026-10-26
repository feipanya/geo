"""M3 第 1 批：D-08 竞品排名与关键词、D-09 视频、E-10 竞品自动发现、B-20 候选池、E-04 信源权重、
E-12 滞后期、E-13 Before/After、D-07 断层。"""

from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.db.models import AnswerBrandRanking, Question, QuestionCandidate, RawAnswer
from app.db.session import system_session
from app.providers import mock
from app.services import candidates, settings_store
from tests.integration.test_monitoring import DAYS, raw, seeded


@pytest.fixture(autouse=True)
def _clean():
    mock.reset()
    yield
    mock.reset()
    settings_store.delete(settings_store.METRIC_BREAKS)


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def base(ws, bid):
    return f"/api/admin/workspaces/{ws}/brands/{bid}"


def test_competitor_board_own_row_uses_effective_values(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    body = client.get(f"{base(ws, bid)}/monitor/competitors", headers=owner).json()
    rows = raw(ws)
    mentioned = [r for r in rows if r.mention_position is not None]
    own = body["board"][0]
    assert own["kind"] == "own" and own["name"] == "乐朋塔"
    assert (own["appearance"]["x"], own["appearance"]["n"]) == (len(mentioned), 12)
    by_name = {b["name"]: b for b in body["board"][1:]}
    assert by_name["竞品甲"]["kind"] == "competitor"  # make_brand 登记过
    assert by_name["竞品乙"]["kind"] == "other"
    assert by_name["竞品甲"]["appearance"]["x"] == 12  # Mock 每条回答都列出三家竞品
    # 本品没被提及的回答里，任何上榜竞品都算排在本品前面
    assert by_name["竞品甲"]["ahead_of_own"] >= 12 - len(mentioned)
    # 人工把一条回答改判为未提及：本品行立即按有效值变化
    target = mentioned[0]
    client.post(f"{base(ws, bid)}/monitor/answers/{target.id}/correct", headers=owner,
                json={"field": "mention_position", "value": None})  # fmt: skip
    body = client.get(f"{base(ws, bid)}/monitor/competitors", headers=owner).json()
    assert body["board"][0]["appearance"]["x"] == len(mentioned) - 1
    assert {p["platform_code"] for p in body["by_platform"]} == {"doubao", "deepseek"}


def test_keyword_tags_split_by_nature_and_compare_previous_window(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    body = client.get(f"{base(ws, bid)}/monitor/competitors", headers=owner).json()
    mentioned = [r for r in raw(ws) if r.mention_position is not None]
    neg = {t["keyword"]: t for t in body["negative"]}
    pos = {t["keyword"]: t for t in body["positive"]}
    assert neg["售后慢"]["count"] == len(mentioned) and neg["售后慢"]["previous"] == 0 and neg["售后慢"]["rising"]
    assert pos["性价比高"]["count"] == len(mentioned)
    assert set(neg["售后慢"]["platforms"]) <= {"doubao", "deepseek"}


def test_videos_give_rule_based_conclusions(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    body = client.get(f"{base(ws, bid)}/monitor/videos", headers=owner).json()
    plats = {p["platform_code"]: p for p in body["platforms"]}
    assert plats["doubao"]["with_video"] == {"value": 1.0, "x": 6, "n": 6}
    assert plats["doubao"]["sources"] == {"抖音": 6}  # 供应商没给来源，按链接域名推断
    assert any("100% 的视频引用来自抖音" in c for c in body["conclusions"])
    assert body["top_videos"] and body["top_videos"][0]["source"] == "抖音"


def test_competitor_discovery_confirm_ignore_restore(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    url = f"{base(ws, bid)}/competitors/discovered"
    pending = {d["name"] for d in client.get(url, headers=owner).json()["pending"]}
    assert pending == {"竞品乙", "竞品丙"}  # 竞品甲已登记，本品不进队列

    resp = client.post(f"{url}/resolve", headers=owner, json={"name": "竞品乙", "decision": "confirm"})
    assert resp.status_code == 200 and resp.json()["competitor_id"]
    listed = {c["name"]: c for c in client.get(f"{base(ws, bid)}/competitors", headers=owner).json()}
    assert listed["竞品乙"]["is_auto_found"] and listed["竞品乙"]["is_confirmed"]
    with system_session() as s:  # 历史排名里的竞品标记跟着重算
        flags = set(s.scalars(select(AnswerBrandRanking.is_known_competitor).where(
            AnswerBrandRanking.workspace_id == ws, AnswerBrandRanking.brand_name == "竞品乙")))  # fmt: skip
    assert flags == {True}

    client.post(f"{url}/resolve", headers=owner, json={"name": "竞品丙", "decision": "ignore"})
    body = client.get(url, headers=owner).json()
    assert body["pending"] == [] and [i["name"] for i in body["ignored"]] == ["竞品丙"]
    assert "竞品丙" not in {c["name"] for c in client.get(f"{base(ws, bid)}/competitors", headers=owner).json()}
    assert (
        client.post(f"{url}/resolve", headers=owner, json={"name": "竞品乙", "decision": "confirm"}).status_code == 409
    )

    client.post(f"{url}/resolve", headers=owner, json={"name": "竞品丙", "decision": "restore"})
    assert {d["name"] for d in client.get(url, headers=owner).json()["pending"]} == {"竞品丙"}


def test_competitor_name_change_reclassifies_rankings(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    client.post(f"{base(ws, bid)}/competitors", headers=owner, json={"name": "竞品丙", "domains": [], "aliases": []})
    with system_session() as s:
        flags = set(s.scalars(select(AnswerBrandRanking.is_known_competitor).where(
            AnswerBrandRanking.workspace_id == ws, AnswerBrandRanking.brand_name == "竞品丙")))  # fmt: skip
    assert flags == {True}


def test_candidates_recorded_at_ingest_and_backfill_matches(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    url = f"{base(ws, bid)}/question-candidates"
    body = client.get(url, headers=owner).json()
    items = {i["text"]: i for i in body["items"]}
    # Mock 每条回答推荐一条「{问题}有哪些注意事项？」：每题 3 天 × 2 平台 = 6 次
    assert items["问题0有哪些注意事项？"]["occurrence_count"] == 6
    assert set(items["问题0有哪些注意事项？"]["platforms"]) == {"doubao", "deepseek"}
    assert body["counts"] == {"pending": 2, "adopted": 0, "rejected": 0}

    with system_session() as s, s.begin():  # 回填与入库时的回流结果一致
        s.execute(update(QuestionCandidate).where(QuestionCandidate.brand_id == bid).values(occurrence_count=99))
        assert candidates.backfill(s, bid) == 2
    assert client.get(url, headers=owner).json()["items"][0]["occurrence_count"] == 6

    cid = items["问题0有哪些注意事项？"]["id"]
    resp = client.post(f"{url}/{cid}/adopt", headers=owner, json={"tier": "important"})
    assert resp.status_code == 200 and resp.json()["status"] == "adopted"
    with system_session() as s:
        q = s.scalar(select(Question).where(Question.brand_id == bid, Question.text == "问题0有哪些注意事项？"))
    assert q.source == "recommended" and q.tier == "important"
    assert client.post(f"{url}/{cid}/adopt", headers=owner, json={}).status_code == 409
    other = items["问题1有哪些注意事项？"]["id"]
    assert client.post(f"{url}/{other}/reject", headers=owner).json()["status"] == "rejected"
    assert client.get(url, headers=owner).json()["counts"] == {"pending": 0, "adopted": 1, "rejected": 1}


def test_candidates_skip_questions_already_monitored(make_workspace):
    from tests.integration.test_pipeline import make_brand, run_to_completion

    ws, bid = make_brand(make_workspace, questions=1)
    with system_session() as s, s.begin():
        s.add(Question(workspace_id=ws, brand_id=bid, text="问题0有哪些注意事项？", tier="longtail"))
    run_to_completion(ws, run_date=DAYS[0])
    with system_session() as s:
        texts = set(s.scalars(select(QuestionCandidate.text).where(QuestionCandidate.brand_id == bid)))
    assert "问题0有哪些注意事项？" not in texts


def test_platform_weights(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    body = client.get(f"{base(ws, bid)}/tracking/platform-weights", headers=owner).json()
    domains = {d["domain"]: d for d in body["domains"]}
    zhihu = domains["zhuanlan.zhihu.com"]  # Mock 前三条信源被引用，知乎是第一条
    assert zhihu["citation_rate"] == {"value": 1.0, "x": 12, "n": 12}
    assert zhihu["by_platform"]["doubao"] == {"referenced": 6, "cited": 6}
    assert domains["xiaohongshu.com"]["citation_rate"]["x"] == 0
    third = next(o for o in body["by_owner"] if o["owner_type"] == "third")
    assert third["by_platform"]["doubao"]["n"] == 6 * 6  # 每条回答 6 条信源


def _register(client, owner, ws, bid, published_at, title="x"):
    from tests.integration.test_insights import cited_zhihu

    ref, _ = cited_zhihu(ws)
    resp = client.post(f"{base(ws, bid)}/tracking/articles", headers=owner,
                       json={"url": ref.url, "title": title, "published_at": published_at})  # fmt: skip
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_lag_stats_by_platform(client, make_workspace, owner):
    from tests.integration.test_insights import cited_zhihu

    ws, bid = seeded(make_workspace)
    _, answer = cited_zhihu(ws)  # 登记的这条链接只出现在这一条回答里
    _register(client, owner, ws, bid, f"{DAYS[0] - timedelta(days=2)}T10:00:00+08:00")
    body = client.get(f"{base(ws, bid)}/tracking/lag-stats", headers=owner).json()
    assert body["articles"] == 1
    assert body["overall"]["referenced"] == {"median": 2.0, "n": 1, "pending": 0, "min": 2, "max": 2}
    by_platform = {p["platform_code"]: p for p in body["by_platform"]}
    assert set(by_platform) == {"doubao", "deepseek"}
    hit = by_platform[answer.platform_code]
    other = by_platform[({"doubao", "deepseek"} - {answer.platform_code}).pop()]
    assert hit["cited"]["median"] == 2.0 and hit["cited"]["n"] == 1
    assert other["referenced"] == {"median": None, "n": 0, "pending": 1, "min": None, "max": None}


def test_before_after_flags_low_confidence_honestly(client, make_workspace, owner):
    ws, bid = seeded(make_workspace, control=True)
    aid = _register(client, owner, ws, bid, f"{DAYS[0]}T10:00:00+08:00")
    body = client.get(f"{base(ws, bid)}/tracking/before-after/{aid}", headers=owner).json()
    assert body["before"] == {"start": str(DAYS[0] - timedelta(days=7)), "end": str(DAYS[0] - timedelta(days=1))}
    assert body["observed_days"] == 2  # 发文当天不计入，之后只有两天数据
    assert body["mention_rate"]["previous"]["n"] == 0 and body["mention_rate"]["n"] == 8
    assert body["confidence"] == "low"
    assert any("观察期未满" in r for r in body["reasons"]) and any("样本不足" in r for r in body["reasons"])
    assert body["control_after"]["n"] == 4  # 对照组 1 题 × 2 平台 × 2 天

    # 同期另一篇没设目标问题的文章：无法单独归因
    with system_session() as s:
        other_url = s.scalars(select(RawAnswer.share_url).where(RawAnswer.workspace_id == ws)).first()
    body = {"url": other_url, "title": "另一篇", "published_at": f"{DAYS[1]}T09:00:00+08:00"}
    resp = client.post(f"{base(ws, bid)}/tracking/articles", headers=owner, json=body)
    assert resp.status_code == 201
    result = client.get(f"{base(ws, bid)}/tracking/before-after/{aid}", headers=owner).json()
    assert [c["title"] for c in result["concurrent"]] == ["另一篇"]


def test_trend_breaks_include_metric_changes_and_llm_fill(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    settings_store.put(settings_store.METRIC_BREAKS, {"items": [{"date": str(DAYS[1]), "label": "提及判定改为含别名"}]})
    with system_session() as s, s.begin():
        s.execute(update(RawAnswer).where(RawAnswer.workspace_id == ws, RawAnswer.run_date == DAYS[2])
                  .values(llm_filled=["sentiment"]))  # fmt: skip
    body = client.get(f"/api/admin/workspaces/{ws}/brands/{bid}/monitor/trends", headers=owner).json()
    kinds = {(b["kind"], b["run_date"]) for b in body["breaks"]}
    assert ("metric_change", str(DAYS[1])) in kinds and ("llm_fill", str(DAYS[2])) in kinds
    label = next(b["label"] for b in body["breaks"] if b["kind"] == "metric_change")
    assert label == "提及判定改为含别名"
