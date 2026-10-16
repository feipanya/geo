"""F-08 – F-11：审核前自动检测、提交审核、审核台改稿须重测、打回必选原因、审核记录与打回率 / 修改量统计。"""

import pytest
from sqlalchemy import select

from app.db.models import ArticleReview
from app.db.session import system_session
from app.llm.adapters import mock as mock_llm
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture

pytestmark = pytest.mark.usefixtures("prompts_synced")


def _new(client, ctx) -> str:
    r = client.post(f"{ctx['base']}/articles/generate", headers=ctx["op"], json={"keywords": ["蛋白粉怎么选"]})
    return f"{ctx['base']}/articles/{r.json()['article_id']}"


def test_generation_runs_checks_automatically(client, ctx):
    url = _new(client, ctx)
    a = client.get(url, headers=ctx["op"]).json()
    assert a["check_current"] is True and a["checking"] is None
    ai = a["check"]["ai"]
    assert ai["score"] == 6 + 12 + 8 + 20 + 5  # 维度分截到 0–20 再由代码求和（模拟给了 repetitive=25）
    assert ai["dropped"] == 1 and [i["dimension"] for i in ai["issues"]] == ["repetitive"]  # 正文里找不到的证据丢弃
    assert a["check"]["sensitive"]["forbidden"] == [] and a["check"]["guideline"]["missing"] == []
    assert a["check"]["duplicate"]["kb"][0]["title"] == "产品手册"  # 与知识库有少量重合（必须包含的说法出自资料）
    assert a["check"]["overall"] in ("ok", "warn") and a["can_edit"] and not a["can_review"]


def test_submit_review_edit_recheck_approve(client, ctx):
    url = _new(client, ctx)
    body = client.get(url, headers=ctx["op"]).json()["body"]
    r = client.patch(url, headers=ctx["op"], json={"body": body + "\n\n运营补的一段。"})
    assert r.json()["check_current"] is False
    r = client.post(f"{url}/submit-review", headers=ctx["op"])
    assert r.status_code == 409 and r.json()["code"] == "CHECK_REQUIRED"  # 改过稿要先重新检测
    assert client.post(f"{url}/check", headers=ctx["op"]).status_code == 202
    assert client.post(f"{url}/submit-review", headers=ctx["rv"]).status_code == 403  # 审核员不提交
    r = client.post(f"{url}/submit-review", headers=ctx["op"])
    assert r.status_code == 200 and r.json()["status"] == "pending_review"

    assert client.patch(url, headers=ctx["op"], json={"title": "运营再改"}).json()["code"] == "NOT_EDITABLE"
    assert client.post(f"{url}/approve", headers=ctx["op"]).status_code == 403  # 运营不能审核
    r = client.patch(url, headers=ctx["rv"], json={"body": body + "\n\n审核员删改后的结尾。", "note": "改结尾"})
    assert r.status_code == 200 and r.json()["check_current"] is False  # 审核台左栏可编辑
    assert client.post(f"{url}/approve", headers=ctx["rv"]).json()["code"] == "CHECK_REQUIRED"
    assert client.post(f"{url}/check", headers=ctx["rv"]).status_code == 202
    r = client.post(f"{url}/approve", headers=ctx["rv"])
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["reviewed_by"]
    assert client.patch(url, headers=ctx["op"], json={"title": "x"}).status_code == 409
    with system_session() as s:
        [review] = s.scalars(select(ArticleReview).where(ArticleReview.article_id == r.json()["id"]))
    assert review.decision == "approved" and review.prompt_version == "v1" and review.chars_changed > 0


def test_reject_requires_category_then_stats(client, ctx):
    url = _new(client, ctx)
    client.post(f"{url}/submit-review", headers=ctx["op"])
    assert client.post(f"{url}/reject", headers=ctx["rv"], json={}).status_code == 400  # 必须选原因
    assert client.post(f"{url}/reject", headers=ctx["rv"], json={"reject_category": "其它"}).status_code == 400
    r = client.post(
        f"{url}/reject", headers=ctx["rv"], json={"reject_category": "ai_flavor", "reject_reason": "套话多"}
    )
    assert (
        r.json()["status"] == "rejected"
        and r.json()["reject_category"] == "ai_flavor"
        and r.json()["can_edit"] is False
    )
    assert client.get(url, headers=ctx["op"]).json()["can_edit"] is True  # 打回后回到运营手里

    body = client.get(url, headers=ctx["op"]).json()["body"]
    client.patch(url, headers=ctx["op"], json={"body": body.replace("（模拟）", "", 3)})
    client.post(f"{url}/check", headers=ctx["op"])
    assert client.post(f"{url}/submit-review", headers=ctx["op"]).status_code == 200
    r = client.post(f"{url}/approve", headers=ctx["rv"])
    assert r.json()["reject_category"] is None  # 文章上只留最近一次结论

    stats = client.get(f"{ctx['base']}/articles/review-stats", headers=ctx["rv"]).json()
    assert stats["reviewed"] == 2 and stats["rejected"] == 1  # 同一篇打回一次再通过：两次决定
    assert {c["category"]: c["count"] for c in stats["by_category"]}["ai_flavor"] == 1
    [v] = stats["by_version"]
    assert v["prompt_version"] == "v1" and v["reject_rate"] == 0.5 and v["avg_chars_changed"] > 0


def test_incomplete_check_blocks_submit_and_forbidden_words_flagged(client, ctx):
    url = _new(client, ctx)
    mock_llm.script("ai_detect", ["server_error"] * 4)  # 主模型与备用模型各重试一次，全部失败
    client.post(f"{url}/check", headers=ctx["op"])
    a = client.get(url, headers=ctx["op"]).json()
    assert a["check"]["ai"]["status"] == "failed" and a["check"]["overall"] == "incomplete" and not a["check_current"]
    assert a["check"]["duplicate"]["rate"] == 0  # 其余三项照常跑完
    assert client.post(f"{url}/submit-review", headers=ctx["op"]).json()["code"] == "CHECK_REQUIRED"

    body = a["body"]
    client.patch(url, headers=ctx["op"], json={"body": body + "\n\n这是市面上最好的蛋白粉，第一选择。"})
    client.post(f"{url}/check", headers=ctx["op"])
    a = client.get(url, headers=ctx["op"]).json()
    sens = a["check"]["sensitive"]
    assert [h["word"] for h in sens["forbidden"]] == ["最好"] and "第一" in [h["word"] for h in sens["system"]]
    assert a["check"]["overall"] == "block" and a["check_current"]
    assert client.post(f"{url}/submit-review", headers=ctx["op"]).status_code == 200  # 标红给审核员看，由审核员决定
