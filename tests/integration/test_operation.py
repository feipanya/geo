"""M3 第 2 批：运营中心（E-05 – E-09）、内容任务、缺口一键建选题（E-03）、客户概览（D-03）。"""

import pytest
from sqlalchemy import select

from app.db.models import Article, AttributionAnalysis, Question
from app.db.session import system_session
from app.providers import mock
from tests.integration.test_monitoring import DAYS, raw, seeded


@pytest.fixture(autouse=True)
def _clean():
    mock.reset()
    yield
    mock.reset()


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def base(ws, bid):
    return f"/api/admin/workspaces/{ws}/brands/{bid}"


def first_question(ws):
    with system_session() as s:
        return s.scalar(select(Question).where(Question.workspace_id == ws).order_by(Question.id))


def test_daily_list_uses_raw_counts_and_rolling_compare(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    body = client.get(f"{base(ws, bid)}/operation/daily", headers=owner).json()
    assert body["run_date"] == str(DAYS[-1]) and len(body["items"]) == 2
    rows = [r for r in raw(ws) if r.run_date == DAYS[-1]]
    for item in body["items"]:
        mine = [r for r in rows if r.question_id == item["question_id"]]
        assert item["day"]["n"] == len(mine) == 2
        assert item["day"]["x"] == sum(1 for r in mine if r.mention_position is not None)
        assert item["rolling"]["n"] == 6  # 3 天 × 2 平台
        assert item["rolling"]["reason"] in ("insufficient_samples", "no_data")  # 单问题样本小，不判升降
        assert item["status"] in ("stable", "negative_new") and item["attribution"] is None
    assert sum(body["counts"].values()) == 2


def test_detail_summary_evidence_and_rule_suggestions(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    q = first_question(ws)
    body = client.get(f"{base(ws, bid)}/operation/daily/{q.id}", headers=owner).json()
    assert body["summary"].startswith("2 个平台检测 2 次")
    assert "近 7 日提及" in body["summary"]
    assert {a["platform_name"] for a in body["answers"]} == {"豆包", "DeepSeek"}
    assert all(a["screenshot_status"] == "pending" and a["share_url"] for a in body["answers"])  # 截图还没转存
    keys = {sg["key"]: sg for sg in body["suggestions"]}
    # 还没有任何自有内容：每个平台都「没被搜到」→ 建新内容 + 跳转看检索词
    assert keys["no_content"]["action"] == "create_new" and keys["no_content"]["kind"] == "task"
    assert keys["no_content"]["payload"]["target_keywords"]  # 带上模型实际检索词
    assert keys["view_keywords"]["kind"] == "link"
    unmentioned = [a for a in body["answers"] if a["mention_position"] is None]
    if unmentioned:  # Mock 未提及时竞品甲排第 1
        assert keys["wrong_platform:竞品甲"]["payload"]["rival"] == "竞品甲"
    if any(a["mention_position"] is not None for a in body["answers"]):
        assert keys["negative_coverage:售后慢"]["action"] == "generate_counter"
    assert all(sg["task_id"] is None for sg in body["suggestions"])
    assert body["attribution"] is None


def test_act_creates_one_task_per_suggestion_and_validates_key(client, make_workspace, make_user, login, owner):
    ws, bid = seeded(make_workspace)
    q = first_question(ws)
    url = f"{base(ws, bid)}/operation/actions"
    body = {"run_date": str(DAYS[-1]), "question_id": q.id, "key": "no_content"}
    first = client.post(url, headers=owner, json=body).json()
    assert first["created"] and first["title"].startswith("【待生成】创建新内容")
    again = client.post(url, headers=owner, json=body).json()
    assert again == {**first, "created": False}  # 重复点击返回已有任务
    with system_session() as s:
        a = s.get(Article, first["article_id"])
    assert a.status == "draft" and a.body is None and a.source_type == "operation_suggestion"
    assert a.target_question_id == q.id and a.target_keywords and a.source_ref["suggestion"]["type"] == "no_content"
    detail = client.get(f"{base(ws, bid)}/operation/daily/{q.id}", headers=owner).json()
    assert next(sg for sg in detail["suggestions"] if sg["key"] == "no_content")["task_id"] == first["article_id"]

    assert client.post(url, headers=owner, json={**body, "key": "view_keywords"}).status_code == 422  # 跳转不需要执行
    assert client.post(url, headers=owner, json={**body, "key": "made_up"}).status_code == 404
    reviewer = login(make_user([("reviewer", ws)]))
    assert client.post(url, headers=reviewer, json=body).status_code == 403  # 审核员不能建内容任务


def test_negative_keyword_task_shared_with_operation_suggestion(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    url = f"{base(ws, bid)}/operation/negative-keywords/to-task"
    first = client.post(url, headers=owner, json={"keyword": "售后慢"}).json()
    assert first["created"] and "售后慢" in first["title"]
    with system_session() as s:
        a = s.get(Article, first["article_id"])
    assert a.source_type == "negative_keyword" and a.source_ref["keyword"] == "售后慢"
    assert a.source_ref["question_ids"] and a.source_ref["sources"]  # 带上相关问题与被引用的信源
    # 运营中心里同一个负面词的建议，指向同一个任务
    for q in [r for r in raw(ws) if r.mention_position is not None and r.run_date == DAYS[-1]][:1]:
        act = {"run_date": str(DAYS[-1]), "question_id": q.question_id, "key": "negative_coverage:售后慢"}
        resp = client.post(f"{base(ws, bid)}/operation/actions", headers=owner, json=act)
        assert resp.json() == {**first, "created": False}
    assert client.post(url, headers=owner, json={"keyword": "不存在的词"}).status_code == 404


def test_keyword_gap_task_removes_gap(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    gaps = {g["keyword"] for g in client.get(f"{base(ws, bid)}/search-keywords/gaps", headers=owner).json()["gaps"]}
    assert "问题0 推荐" in gaps
    resp = client.post(f"{base(ws, bid)}/search-keywords/to-task", headers=owner, json={"keyword": "问题0 推荐"})
    assert resp.status_code == 200 and resp.json()["created"]
    gaps = {g["keyword"] for g in client.get(f"{base(ws, bid)}/search-keywords/gaps", headers=owner).json()["gaps"]}
    assert "问题0 推荐" not in gaps  # 已有内容任务瞄准它
    assert client.post(f"{base(ws, bid)}/search-keywords/to-task", headers=owner,
                       json={"keyword": "没人搜过"}).status_code == 404  # fmt: skip


def test_content_task_list_and_cancel(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    t = client.post(f"{base(ws, bid)}/search-keywords/to-task", headers=owner, json={"keyword": "问题1 对比"}).json()
    tasks = client.get(f"{base(ws, bid)}/content-tasks", headers=owner).json()
    assert [x["id"] for x in tasks] == [t["article_id"]] and tasks[0]["target_keywords"] == ["问题1 对比"]
    assert client.delete(f"{base(ws, bid)}/content-tasks/{t['article_id']}", headers=owner).status_code == 204
    assert client.get(f"{base(ws, bid)}/content-tasks", headers=owner).json() == []
    assert client.delete(f"{base(ws, bid)}/content-tasks/{t['article_id']}", headers=owner).status_code == 404
    again = client.post(
        f"{base(ws, bid)}/search-keywords/to-task", headers=owner, json={"keyword": "问题1 对比"}
    ).json()
    assert again["created"] and again["article_id"] != t["article_id"]  # 取消后可以重新建


def test_llm_suggestions_merge_into_rules(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    q = first_question(ws)
    with system_session() as s, s.begin():
        s.add(AttributionAnalysis(
            workspace_id=ws, run_date=DAYS[-1], question_id=q.id, status="succeeded",
            competitor_reason="竞品引用了评测", gap_type="no_content", confidence="low",
            detail={"platform_specific": None, "evidence": []},
            suggestions=[
                {"type": "no_content", "text": "按检索词写一篇对比评测", "action": "create_new", "payload": {},
                 "expected_impact": "high"},
                {"type": "weak_content", "text": "标题对齐检索词", "action": "adjust_title",
                 "payload": {"target_platform": "doubao"}, "expected_impact": "medium"},
            ],
        ))  # fmt: skip
    body = client.get(f"{base(ws, bid)}/operation/daily/{q.id}", headers=owner).json()
    keys = {sg["key"]: sg for sg in body["suggestions"]}
    assert keys["no_content"]["source"] == "rule+llm" and keys["no_content"]["text"] == "按检索词写一篇对比评测"
    assert keys["no_content"]["rationale"].endswith("补一篇")  # 规则原文保留为理由
    llm = next(sg for sg in body["suggestions"] if sg["source"] == "llm")
    assert llm["action_label"] == "调整标题"
    assert body["attribution"]["competitor_reason"] == "竞品引用了评测" and body["attribution"]["confidence"] == "low"
    resp = client.post(f"{base(ws, bid)}/operation/actions", headers=owner,
                       json={"run_date": str(DAYS[-1]), "question_id": q.id, "key": llm["key"]})  # fmt: skip
    assert resp.status_code == 200 and resp.json()["title"].startswith("【待生成】调整标题")


def test_workspace_overview_steps(client, make_workspace, owner):
    ws, bid = seeded(make_workspace)
    body = client.get(f"/api/admin/workspaces/{ws}/overview", headers=owner).json()
    steps = {s["key"]: s for s in body["steps"]}
    assert steps["knowledge"]["status"] == "todo"  # 还没有自有域名
    assert steps["questions"]["status"] == "done" and steps["direction"]["status"] == "later"
    assert steps["operation"]["status"] == "todo" and steps["tracking"]["status"] == "todo"
    assert body["question_count"] == 2 and body["questions_by_tier"] == {"core": 2}
    assert body["month_calls"] >= 0 and body["brands"][0]["mention_rate"]["n"] == 12
    client.post(f"{base(ws, bid)}/search-keywords/to-task", headers=owner, json={"keyword": "问题0 推荐"})
    steps = {s["key"]: s for s in client.get(f"/api/admin/workspaces/{ws}/overview", headers=owner).json()["steps"]}
    assert steps["operation"]["status"] == "done"
