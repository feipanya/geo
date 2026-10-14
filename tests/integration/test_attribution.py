"""M3 第 4 批：归因预生成（E-06）、大模型补强建议、能力降级补算（B-04）。

全程 Mock 大模型与 MockProvider；需要确定结果的地方直接改有效判定（提及位置）或给 Mock 大模型脚本化输出。
"""

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app import cli
from app.core import locks
from app.db.models import AlertLog, ArticleUrl, AttributionAnalysis, CostRecord, LlmCallLog, Question, RawAnswer
from app.db.session import system_session
from app.llm.adapters import mock as mock_llm
from app.providers import mock as mock_provider
from app.services import attribution
from app.services.monitoring import scheduling, submit
from app.tasks import monitor as monitor_tasks
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture
from tests.integration.test_pipeline import RUN, make_brand, run_to_completion

FILL_ALL = ["mention_position", "mention_context", "sentiment"]
pytestmark = pytest.mark.usefixtures("prompts_synced")


@pytest.fixture(autouse=True)
def _clean():
    mock_provider.reset()
    yield
    mock_provider.reset()


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def base(ws, bid):
    return f"/api/admin/workspaces/{ws}/brands/{bid}"


def questions(ws):
    with system_session() as s:
        return list(s.scalars(select(Question).where(Question.workspace_id == ws).order_by(Question.id)))


def results(ws):
    with system_session() as s:
        rows = s.scalars(select(AttributionAnalysis).where(AttributionAnalysis.workspace_id == ws))
        return {r.question_id: r for r in rows}


def answers(ws, run_date=RUN):
    with system_session() as s:
        return list(
            s.scalars(
                select(RawAnswer).where(RawAnswer.workspace_id == ws, RawAnswer.run_date == run_date)
                .order_by(RawAnswer.id)
            )
        )  # fmt: skip


def set_position(ws, question_id, position):
    with system_session() as s, s.begin():
        s.execute(
            update(RawAnswer)
            .where(RawAnswer.workspace_id == ws, RawAnswer.question_id == question_id)
            .values(mention_position=position)
        )


def llm_calls(ws, task_type):
    with system_session() as s:
        return s.scalar(
            select(func.count()).select_from(LlmCallLog)
            .where(LlmCallLog.workspace_id == ws, LlmCallLog.task_type == task_type)
        )  # fmt: skip


def sent_prompt(question_text):
    return next(
        c.messages[0]["content"] for c in mock_llm.calls
        if c.meta.get("task_type") == "attribution" and f"【提问】{question_text}" in c.messages[0]["content"]
    )  # fmt: skip


# ---- 触发 ------------------------------------------------------------------------------


def test_generation_starts_only_after_every_core_batch_settles(make_workspace):
    ws, bid = make_brand(make_workspace, questions=2, reasoning_ids=(0,))  # 两种模式 → 两批
    created = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    assert len(created) == 2
    for tid in created:
        assert submit.submit_task(tid) is submit.Outcome.SUBMITTED
    assert monitor_tasks.poll(created[0]) == "completed"
    assert results(ws) == {}  # 另一批还没收尾，不生成
    assert monitor_tasks.poll(created[1]) == "completed"
    got = results(ws)
    assert set(got) == {q.id for q in questions(ws)}
    assert {r.status for r in got.values()} <= {"succeeded", "skipped"}


# ---- 输入、输出、跳过与幂等 ------------------------------------------------------------


def test_attribution_inputs_outputs_skip_and_idempotency(make_workspace, client, owner):
    ws, bid = make_brand(make_workspace, questions=3, reasoning_ids=(1,))
    run_to_completion(ws)
    q0, q1, q2 = questions(ws)
    set_position(ws, q0.id, None)
    set_position(ws, q1.id, 3)
    set_position(ws, q2.id, 1)  # 各平台都排第一 → 跳过，不调用
    report = attribution.generate_for_brand(bid, RUN)
    assert dict(report.counts) == {"succeeded": 2, "skipped": 1}
    got = results(ws)
    assert got[q2.id].status == "skipped" and got[q2.id].cost is None and got[q2.id].detail["reason"] == "all_first"

    a0, a1 = got[q0.id], got[q1.id]
    assert (a0.status, a0.gap_type, a0.model, a0.prompt_version) == ("succeeded", "no_content", "claude-opus-5-5", "v1")
    assert a0.confidence == "low" and a0.detail["model_confidence"] == "medium"  # 没有推理过程，一律 low
    assert a1.confidence == "medium" and a1.detail["has_reasoning"]  # 深度思考模式有推理过程
    [ev] = a0.detail["evidence"]
    assert ev["index"] == 1 and ev["url"] and ev["platforms"]
    [sg] = a0.suggestions
    assert (sg["type"], sg["action"]) == ("no_content", "create_new") and sg["payload"]["target_keywords"]
    with system_session() as s:  # 归因与建议两次调用的成本都记在这个问题上，并进成本中心
        spent = s.scalar(
            select(func.sum(CostRecord.amount)).where(
                CostRecord.workspace_id == ws, CostRecord.source == "llm", CostRecord.ref_type == "question",
                CostRecord.ref_id == q0.id,
            )
        )  # fmt: skip
    assert a0.cost == spent and a0.input_tokens > 0

    # 输入：合并各平台、信源跨平台编号、推理过程只在有时出现
    prompt = sent_prompt(q0.text)
    assert "## 豆包 · 联网搜索" in prompt and "## DeepSeek · 联网搜索" in prompt and "本品：未提及" in prompt
    assert "【本品别名】Lebonta" in prompt and "【已登记的竞品】竞品甲" in prompt and "【被引用的信源】[1] " in prompt
    assert "模型推理过程：\n" not in prompt and "模型推理过程：\n（模拟推理过程）" in sent_prompt(q1.text)

    # 重跑：已成功 / 已跳过的不再调用
    calls = llm_calls(ws, "attribution")
    assert dict(attribution.generate_for_brand(bid, RUN).counts) == {"exists": 3}
    assert llm_calls(ws, "attribution") == calls == 2

    # 运营中心：归因 + 大模型文字替换同类型规则建议（规则原文留作理由）
    body = client.get(f"{base(ws, bid)}/operation/daily/{q0.id}?run_date={RUN}", headers=owner).json()
    attr = body["attribution"]
    assert attr["status"] == "succeeded" and attr["has_reasoning"] is False and attr["evidence"][0]["platforms"]
    merged = next(x for x in body["suggestions"] if x["key"] == "no_content")
    assert merged["source"] == "rule+llm" and merged["text"].startswith("（模拟）") and merged["rationale"]
    daily = client.get(f"{base(ws, bid)}/operation/daily?run_date={RUN}", headers=owner).json()
    assert {i["question_id"]: i["attribution"] for i in daily["items"]} == {
        q0.id: "succeeded",
        q1.id: "succeeded",
        q2.id: "skipped",
    }


def test_model_output_is_validated_before_storing(make_workspace):
    ws, bid = make_brand(make_workspace, questions=1)
    other_ws, other_bid = make_brand(make_workspace, questions=1)
    with system_session() as s, s.begin():
        mine = ArticleUrl(workspace_id=ws, brand_id=bid, url="https://a.example.com/1",
                          url_normalized="https://a.example.com/1", title="我的文章")  # fmt: skip
        foreign = ArticleUrl(workspace_id=other_ws, brand_id=other_bid, url="https://b.example.com/1",
                             url_normalized="https://b.example.com/1", title="别人的文章")  # fmt: skip
        s.add_all([mine, foreign])
        s.flush()
        mine_id, foreign_id = mine.id, foreign.id
    run_to_completion(ws)
    [q] = questions(ws)
    set_position(ws, q.id, None)
    mock_llm.script("attribution", [{
        "competitor_reason": "竞品甲的对比评测被引用", "gap_type": "weak_content", "gap_analysis": "说服力不足",
        "platform_specific": "豆包更偏好知乎", "evidence_refs": [2, 99, 2, 0], "confidence": "high",
    }])  # fmt: skip
    item = {"type": "weak_content", "text": " 强化对比数据 ", "action": "generate_enhanced", "expected_impact": "high"}
    mock_llm.script("suggestion", [{"suggestions": [
        {**item,
         "payload": {"article_url_id": mine_id, "target_keywords": [" 对比 ", ""], "target_platform": "doubao"}},
        {**item, "payload": {"article_url_id": foreign_id, "target_keywords": [], "target_platform": "made_up"}},
        {**item, "payload": {"article_url_id": None, "target_keywords": [], "target_platform": None}},
        {**item, "payload": {"article_url_id": None, "target_keywords": [], "target_platform": None}},
    ]}])  # fmt: skip
    assert attribution.generate_question(bid, q.id, RUN).status == "succeeded"
    r = results(ws)[q.id]
    assert r.detail["evidence_refs"] == [2] and [e["index"] for e in r.detail["evidence"]] == [2]  # 超范围、重复的丢弃
    assert r.confidence == "low" and r.detail["model_confidence"] == "high" and r.detail["platform_specific"]
    assert len(r.suggestions) == 3  # 最多 3 条
    assert r.suggestions[0]["payload"] == {"article_url_id": mine_id, "target_keywords": ["对比"],
                                           "target_platform": "doubao"}  # fmt: skip
    assert r.suggestions[0]["text"] == "强化对比数据"
    assert r.suggestions[1]["payload"]["article_url_id"] is None  # 别的品牌的文章编号去掉
    assert r.suggestions[1]["payload"]["target_platform"] is None  # 不是已启用平台的去掉
    prompt = next(c.messages[0]["content"] for c in mock_llm.calls if c.meta.get("task_type") == "suggestion")
    assert f"#{mine_id} 我的文章" in prompt and f"#{foreign_id}" not in prompt  # 只给本品已登记的文章


# ---- 失败与重试 ---------------------------------------------------------------------------


def test_failures_are_recorded_retried_and_never_block_rules(make_workspace, client, owner):
    ws, bid = make_brand(make_workspace, questions=1)
    run_to_completion(ws)
    [q] = questions(ws)
    set_position(ws, q.id, None)
    mock_llm.script("attribution", ["timeout"] * 4)
    assert dict(attribution.generate_for_brand(bid, RUN).counts) == {"failed": 1}
    r = results(ws)[q.id]
    assert r.status == "failed" and "主模型与备用模型都没成功" in r.error and r.suggestions is None
    body = client.get(f"{base(ws, bid)}/operation/daily/{q.id}?run_date={RUN}", headers=owner).json()
    assert body["attribution"]["status"] == "failed" and body["attribution"]["error"]
    assert body["suggestions"] and {x["source"] for x in body["suggestions"]} == {"rule"}  # 规则建议照常

    # 重跑只重试失败的；建议调用失败不影响归因结果
    mock_llm.script("suggestion", ["invalid", "invalid"])
    assert dict(attribution.generate_for_brand(bid, RUN).counts) == {"succeeded": 1}
    r = results(ws)[q.id]
    assert r.status == "succeeded" and r.error is None and r.suggestions is None and r.detail["suggestion"]["error"]
    body = client.get(f"{base(ws, bid)}/operation/daily/{q.id}?run_date={RUN}", headers=owner).json()
    assert body["attribution"]["suggestion_error"] and {x["source"] for x in body["suggestions"]} == {"rule"}


def test_regenerate_endpoint(make_workspace, make_user, login, client, owner):
    ws, bid = make_brand(make_workspace, questions=1)
    run_to_completion(ws)
    [q] = questions(ws)
    set_position(ws, q.id, None)
    assert attribution.generate_question(bid, q.id, RUN).status == "succeeded"
    first = results(ws)[q.id]
    url = f"{base(ws, bid)}/operation/attributions/regenerate"
    body = {"run_date": str(RUN), "question_id": q.id}

    mock_llm.script("attribution", ["refusal", "refusal"])  # 主模型、备用模型都拒答
    resp = client.post(url, headers=owner, json=body)
    assert resp.status_code == 202
    job = client.get(f"/api/admin/tasks/{resp.json()['task_id']}", headers=owner).json()
    assert job["job_type"] == "attribution_generate" and job["status"] == "failed" and job["error"]
    kept = results(ws)[q.id]
    assert kept.status == "succeeded" and kept.updated_at == first.updated_at  # 强制重来失败时保留原来成功的结果

    job = client.get(f"/api/admin/tasks/{client.post(url, headers=owner, json=body).json()['task_id']}",
                     headers=owner).json()  # fmt: skip
    assert job["status"] == "succeeded" and job["result"] == {"outcome": "succeeded"}
    assert results(ws)[q.id].updated_at > first.updated_at

    reviewer = login(make_user([("reviewer", ws)]))
    assert client.post(url, headers=reviewer, json=body).status_code == 403
    other_ws, _ = make_brand(make_workspace, questions=1)
    [foreign] = questions(other_ws)
    assert client.post(url, headers=owner, json={**body, "question_id": foreign.id}).status_code == 404
    with system_session() as s, s.begin():
        extra = Question(workspace_id=ws, brand_id=bid, text="长尾问题", tier="longtail")
        s.add(extra)
        s.flush()
        extra_id = extra.id
    assert client.post(url, headers=owner, json={**body, "question_id": extra_id}).status_code == 422  # 只做核心层


def test_lock_prevents_duplicate_generation(make_workspace):
    ws, bid = make_brand(make_workspace, questions=1)
    run_to_completion(ws)
    [q] = questions(ws)
    set_position(ws, q.id, None)
    with locks.try_lock(f"attribution:{q.id}:{RUN}", 60) as got:
        assert got
        with locks.try_lock(f"attribution:{q.id}:{RUN}", 60) as again:
            assert not again
        assert attribution.generate_question(bid, q.id, RUN).status == "locked"
    assert llm_calls(ws, "attribution") == 0
    assert attribution.generate_question(bid, q.id, RUN).status == "succeeded"  # 锁释放后照常


# ---- 能力降级补算（B-04） -------------------------------------------------------------------


def test_missing_capabilities_are_filled_by_local_model(make_workspace, client, owner):
    ws, bid = make_brand(make_workspace, questions=2)
    before = RUN - timedelta(days=1)
    run_to_completion(ws, run_date=before)  # 这天 Provider 什么都给
    mock_provider.set_missing_fields(set(FILL_ALL))
    run_to_completion(ws)
    assert all(r.llm_filled is None for r in answers(ws, before))
    filled = answers(ws)
    assert filled and all(r.llm_filled == FILL_ALL for r in filled)
    for r in filled:
        mentioned = "乐朋塔" in r.answer_text  # Mock 回答提到本品时正文里有品牌名
        assert (r.mention_position == 1) is mentioned and (r.sentiment == "positive") is mentioned
        assert (r.mention_context is not None) is mentioned
    assert llm_calls(ws, "answer_fill") == len(filled)

    trends = client.get(f"{base(ws, bid)}/monitor/trends?end={RUN}&days=7", headers=owner).json()
    assert [(b["run_date"], b["kind"]) for b in trends["breaks"]] == [(str(RUN), "llm_fill")]  # 判定口径变了
    q = questions(ws)[0]
    detail = client.get(f"{base(ws, bid)}/operation/daily/{q.id}?run_date={RUN}", headers=owner).json()
    assert all(a["llm_filled"] == FILL_ALL for a in detail["answers"])


def test_only_missing_sentiment_skips_unmentioned_answers(make_workspace):
    ws, _ = make_brand(make_workspace, questions=3)
    mock_provider.set_missing_fields({"sentiment"})
    run_to_completion(ws)
    rows = answers(ws)
    mentioned = [r for r in rows if r.mention_position is not None]
    assert all(r.llm_filled == ["sentiment"] for r in rows)
    assert all(r.sentiment == "positive" for r in mentioned)
    assert all(r.sentiment is None for r in rows if r.mention_position is None)
    assert llm_calls(ws, "answer_fill") == len(mentioned)  # 没提及的不调用


def test_failed_fill_defers_attribution_until_daily_safety_net(make_workspace, capsys):
    ws, bid = make_brand(make_workspace, questions=1, platforms=("doubao",))
    mock_provider.set_missing_fields(set(FILL_ALL))
    mock_llm.script("answer_fill", ["timeout"] * 4)  # 入库后补算失败，归因前再补一次也失败
    run_to_completion(ws)
    [row] = answers(ws)
    assert row.llm_filled is None
    with system_session() as s:
        alert = select(AlertLog.id).where(AlertLog.workspace_id == ws, AlertLog.title.like("本地模型补算失败%"))
        assert s.scalar(alert)
    [q] = questions(ws)
    assert attribution.generate_question(bid, q.id, RUN).status == "waiting_fill"
    assert results(ws) == {}

    assert cli.main(["generate-attributions", "--date", str(RUN), "--brand", str(bid)]) == 0
    out = capsys.readouterr().out
    assert "补算判定：成功 1 条" in out
    [row] = answers(ws)
    assert row.llm_filled == FILL_ALL
    assert results(ws)[q.id].status in ("succeeded", "skipped")
