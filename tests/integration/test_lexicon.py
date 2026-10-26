"""F-02 / F-03 / F-04：方向分析（联网搜索计费）、核心词、语义扩展进候选池与去重、候选分类与采纳、问题合并。"""

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.models import CostRecord, Question, QuestionCandidate
from app.db.session import system_session
from app.llm.adapters import mock as mock_llm
from app.services import jobs
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture

pytestmark = pytest.mark.usefixtures("prompts_synced")


@pytest.fixture
def lex(client, make_workspace, make_user, login):
    ws = make_workspace()
    operator = login(make_user([("operator", ws)]))
    reviewer = login(make_user([("reviewer", ws)]))
    brand = client.post(f"/api/admin/workspaces/{ws}/brands", headers=operator, json={"name": "乐朋塔"}).json()["id"]
    return {"ws": ws, "brand": brand, "base": f"/api/admin/workspaces/{ws}/brands/{brand}", "op": operator,
            "rv": reviewer}  # fmt: skip


def _task(client, headers, r):
    assert r.status_code == 202, r.text
    return client.get(f"/api/admin/tasks/{r.json()['task_id']}", headers=headers).json()


def test_direction_analysis_versions_search_cost_and_to_keywords(client, lex):
    base, op = lex["base"], lex["op"]
    assert client.get(f"{base}/direction", headers=op).json() == {"analysis": None, "versions": [],
                                                                  "existing_keywords": []}  # fmt: skip
    task = _task(client, op, client.post(f"{base}/direction/analyze", headers=op))
    assert task["status"] == "succeeded"
    view = client.get(f"{base}/direction", headers=op).json()
    a = view["analysis"]
    assert a["id"] == task["result"]["analysis_id"] and a["search_count"] == 2
    assert a["model"] == "anthropic/claude-opus-5-5" and a["audiences"][0]["typical_questions"]
    sent = mock_llm.calls[-1]
    assert sent.options["web_search"] == {"max_uses": 5}

    with system_session() as s:  # 联网搜索按次计费，与 token 费用记在同一条调用上
        cost = s.scalar(select(CostRecord.amount).where(CostRecord.workspace_id == lex["ws"],
                                                        CostRecord.ref_type == "brand"))  # fmt: skip
    assert cost >= Decimal("2") * Decimal("0.01") * Decimal("7.20")

    _task(client, op, client.post(f"{base}/direction/analyze", headers=op))
    view = client.get(f"{base}/direction", headers=op).json()
    assert len(view["versions"]) == 2 and view["analysis"]["id"] == view["versions"][0]["id"]  # 默认最新一版
    old = client.get(f"{base}/direction", headers=op, params={"analysis_id": view["versions"][1]["id"]}).json()
    assert old["analysis"]["id"] == view["versions"][1]["id"]

    body = {"keywords": [{"term": "新手蛋白粉", "category": "scene_pain"}, {"term": "增肌蛋白粉"},
                         {"term": "新手蛋白粉"}]}  # fmt: skip
    assert client.post(f"{base}/direction/to-keywords", headers=op, json=body).json() == {
        "created": ["新手蛋白粉", "增肌蛋白粉"], "skipped": []}  # fmt: skip
    again = client.post(f"{base}/direction/to-keywords", headers=op, json=body).json()
    assert again == {"created": [], "skipped": ["新手蛋白粉", "增肌蛋白粉"]}
    assert set(client.get(f"{base}/direction", headers=op).json()["existing_keywords"]) == {"新手蛋白粉", "增肌蛋白粉"}
    assert client.post(f"{base}/direction/analyze", headers=lex["rv"]).status_code == 403  # 审核员不能花钱


def test_running_job_blocks_duplicate_click(client, lex):
    job = jobs.create("direction_analyze", workspace_id=lex["ws"], created_by=None, params={"brand_id": lex["brand"]})
    r = client.post(f"{lex['base']}/direction/analyze", headers=lex["op"])
    assert r.status_code == 409 and r.json()["code"] == "JOB_RUNNING"
    jobs.fail(job.id, "测试结束")
    assert client.post(f"{lex['base']}/direction/analyze", headers=lex["op"]).status_code == 202


def test_keywords_crud_and_counts(client, lex):
    base, op = lex["base"], lex["op"]
    k = client.post(f"{base}/keywords", headers=op, json={"term": "蛋白粉", "category": "category_industry"}).json()
    assert client.post(f"{base}/keywords", headers=op, json={"term": "蛋白粉"}).status_code == 409
    assert client.patch(f"{base}/keywords/{k['id']}", headers=op, json={"heat": 80}).json()["heat"] == 80
    with system_session() as s, s.begin():
        s.add(Question(workspace_id=lex["ws"], brand_id=lex["brand"], text="蛋白粉的作用", keyword_id=k["id"]))
    [row] = client.get(f"{base}/keywords", headers=op).json()
    assert row["question_count"] == 1 and row["pending_candidates"] == 0
    assert client.delete(f"{base}/keywords/{k['id']}", headers=op).status_code == 204
    with system_session() as s:  # 问题不删，只是不再挂在这个词下
        assert s.scalar(select(Question.keyword_id).where(Question.text == "蛋白粉的作用")) is None


def test_expand_into_candidate_pool_with_dedupe_then_classify_and_adopt(client, lex):
    base, op = lex["base"], lex["op"]
    client.post(f"{base}/questions", headers=op, json={"text": "蛋白粉怎么选", "tier": "core"})
    k = client.post(f"{base}/keywords", headers=op, json={"term": "蛋白粉", "category": "category_industry"}).json()
    task = _task(client, op, client.post(f"{base}/keywords/{k['id']}/expand", headers=op, json={"count": 8}))
    # Mock 给 8 条：「蛋白粉怎么选？」与已有问题重复；「蛋白粉和代餐有什么区别？」是竞品对比，但没登记竞品
    assert task["status"] == "succeeded" and task["result"] == {"created": 6, "duplicates": 1, "dropped": 1}
    page = client.get(f"{base}/question-candidates", headers=op, params={"origin": "expand"}).json()
    assert page["total"] == 6 and page["unclassified"] == 6
    assert {c["keyword"] for c in page["items"]} == {"蛋白粉"} and all(c["category"] for c in page["items"])
    near = next(c for c in page["items"] if c["text"] == "蛋白粉哪个牌子好？")
    assert near["similar_question"] is None  # 不相近的不标

    again = _task(client, op, client.post(f"{base}/keywords/{k['id']}/expand", headers=op, json={"count": 8}))
    assert again["result"]["created"] == 0  # 再扩一次：全部与候选池里已有的重复

    task = _task(client, op, client.post(f"{base}/question-candidates/classify", headers=op))
    assert task["result"] == {"classified": 6, "failed_batches": 0}
    page = client.get(f"{base}/question-candidates", headers=op, params={"origin": "expand"}).json()
    assert page["unclassified"] == 0 and all(c["tier_suggestion"] for c in page["items"])

    brand_q = next(c for c in page["items"] if c["category"] == "brand_core")
    assert client.post(f"{base}/question-candidates/{brand_q['id']}/adopt", headers=op, json={}).status_code == 200
    with system_session() as s:
        q = s.scalar(select(Question).where(Question.text == brand_q["text"]))
        assert (q.source, q.tier, q.keyword_id, q.category) == ("expand", brand_q["tier_suggestion"], k["id"],
                                                                 "brand_core")  # fmt: skip
    rest = [c["id"] for c in page["items"] if c["id"] != brand_q["id"]]
    r = client.post(f"{base}/question-candidates/adopt-batch", headers=op,
                    json={"ids": [*rest[:2], brand_q["id"]], "tier": "important"}).json()  # fmt: skip
    assert r == {"done": 2, "skipped": [brand_q["id"]]}  # 已处理过的跳过，不中断
    r = client.post(f"{base}/question-candidates/reject-batch", headers=op, json={"ids": rest[2:]}).json()
    assert r["done"] == len(rest) - 2
    with system_session() as s:
        statuses = set(s.scalars(select(QuestionCandidate.status).where(QuestionCandidate.brand_id == lex["brand"])))
    assert statuses == {"adopted", "rejected"}


def test_candidate_list_marks_similar_existing_question(client, lex):
    base, op = lex["base"], lex["op"]
    client.post(f"{base}/questions", headers=op, json={"text": "乳清蛋白粉哪个牌子好"})
    with system_session() as s, s.begin():
        s.add(QuestionCandidate(workspace_id=lex["ws"], brand_id=lex["brand"], text="乳清蛋白粉哪个牌子好用",
                                source_platform="doubao", platforms=["doubao"]))  # fmt: skip
    [c] = client.get(f"{base}/question-candidates", headers=op).json()["items"]
    assert c["origin"] == "recommended" and c["similar_question"] == "乳清蛋白粉哪个牌子好" and c["similarity"] >= 0.6


def test_question_duplicates_and_dedupe(client, lex):
    base, op = lex["base"], lex["op"]
    ids = {}
    for text, tier in [("蛋白粉怎么选？", "longtail"), ("蛋白粉该怎么选呢", "core"), ("健身新手吃什么", "longtail")]:
        ids[text] = client.post(f"{base}/questions", headers=op, json={"text": text, "tier": tier}).json()["id"]
    dup = client.get(f"{base}/questions/duplicates", headers=op).json()
    assert dup["checked"] == 3 and len(dup["groups"]) == 1
    group = dup["groups"][0]
    assert group["keep_id"] == ids["蛋白粉该怎么选呢"] and len(group["members"]) == 2
    assert client.get(f"{base}/questions/duplicates", headers=op, params={"threshold": 0.9}).json()["groups"] == []

    keep, drop = ids["蛋白粉该怎么选呢"], ids["蛋白粉怎么选？"]
    assert (
        client.post(f"{base}/questions/dedupe", headers=op, json={"keep_id": keep, "remove_ids": [keep]}).status_code
        == 422
    )
    r = client.post(f"{base}/questions/dedupe", headers=op, json={"keep_id": keep, "remove_ids": [drop]})
    assert r.status_code == 200 and r.json()["removed"] == 1
    left = {q["id"] for q in client.get(f"{base}/questions", headers=op).json()["items"]}
    assert drop not in left and keep in left
    assert (
        client.post(f"{base}/questions/dedupe", headers=op, json={"keep_id": keep, "remove_ids": [drop]}).status_code
        == 404
    )
