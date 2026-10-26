"""大模型网关（《开发执行方案》§4.1）：路由、prompt、重试与降级、Schema 校验、调用日志与成本（C-09）。

全程用 Mock 适配器（测试环境的默认后端），按顺序注入超时、无效输出、拒答。
"""

from decimal import Decimal

import pytest
from sqlalchemy import delete, select, update

from app.db.models import CostRecord, DailyCostSummary, LlmCallLog, LlmRouteConfig, PromptTemplate
from app.db.session import system_session
from app.llm import gateway
from app.llm.adapters import mock as mock_llm
from app.llm.base import LLMFailed, LLMNotConfigured
from app.llm.schemas.attribution import AttributionOut
from app.services import llm_admin

VARS = {"question": "入门蛋白粉推荐", "brand_name": "乐朋塔", "platform_answers": "## 豆包\n推荐竞品甲"}


@pytest.fixture
def prompts_synced():
    mock_llm.reset()
    llm_admin.sync_prompts()
    yield
    mock_llm.reset()
    with system_session() as s, s.begin():  # 全局表：用完清理，免得影响别的测试
        s.execute(delete(PromptTemplate))


def logs(task_type: str, workspace_id: int | None = None):
    with system_session() as s:
        q = select(LlmCallLog).where(LlmCallLog.task_type == task_type).order_by(LlmCallLog.id)
        if workspace_id is not None:
            q = q.where(LlmCallLog.workspace_id == workspace_id)
        return list(s.scalars(q))


def test_sync_prompts_is_idempotent(prompts_synced):
    again = llm_admin.sync_prompts()
    assert again.added == [] and set(again.skipped) >= {"attribution/v1", "suggestion/v1", "answer_fill/v1"}
    with system_session() as s:
        active = set(s.scalars(select(PromptTemplate.task_type).where(PromptTemplate.is_active)))
    assert {"attribution", "suggestion", "answer_fill"} <= active


def test_run_parses_schema_and_records_cost(prompts_synced, make_workspace):
    ws = make_workspace()
    r = gateway.run("attribution", VARS, schema=AttributionOut, workspace_id=ws, ref=("question", 7))
    assert isinstance(r.data, AttributionOut) and r.data.gap_type == "no_content"
    assert (r.provider, r.model, r.prompt_version, r.attempts, r.fallback_used) == (
        "anthropic", "claude-opus-5-5", "v1", 1, False)  # fmt: skip
    sent = mock_llm.calls[-1]
    assert sent.options == {"effort": "medium"} and sent.max_tokens == 16000 and sent.json_schema is not None
    assert "入门蛋白粉推荐" in sent.messages[0]["content"]
    [entry] = logs("attribution", ws)
    assert entry.status == "ok" and entry.ref_type == "question" and entry.ref_id == 7 and entry.cost == r.cost
    # 单价：Opus 每百万输入 $4、输出 $20，按 fx 7.20 折人民币
    expected = (Decimal(4) * r.input_tokens + Decimal(20) * r.output_tokens) / 10**6 * Decimal("7.20")
    assert r.cost == expected.quantize(Decimal("0.0001"))
    with system_session() as s:
        cost = s.scalar(select(CostRecord).where(CostRecord.workspace_id == ws, CostRecord.source == "llm"))
        summary = s.scalar(select(DailyCostSummary).where(DailyCostSummary.workspace_id == ws,
                                                          DailyCostSummary.source == "llm"))  # fmt: skip
    assert cost.amount == r.cost and cost.model == "claude-opus-5-5" and cost.input_tokens == r.input_tokens
    assert summary.call_count == 1 and summary.total_amount == r.cost  # 并入同一个成本中心（C-09）


def test_invalid_output_retried_once_with_error_attached(prompts_synced, make_workspace):
    ws = make_workspace()
    mock_llm.script("attribution", ["invalid", "ok"])
    r = gateway.run("attribution", VARS, schema=AttributionOut, workspace_id=ws)
    assert r.attempts == 2 and r.data is not None
    assert [e.status for e in logs("attribution", ws)] == ["invalid", "ok"]
    retry = mock_llm.calls[-1].messages
    assert retry[1]["role"] == "assistant" and "不符合要求的 JSON 格式" in retry[2]["content"]


def test_invalid_twice_fails_without_result(prompts_synced, make_workspace):
    ws = make_workspace()
    mock_llm.script("attribution", ["invalid", "invalid"])
    with pytest.raises(LLMFailed, match="两次都不符合格式"):
        gateway.run("attribution", VARS, schema=AttributionOut, workspace_id=ws)
    assert [e.status for e in logs("attribution", ws)] == ["invalid", "invalid"]
    with system_session() as s:  # 不合格的输出也消耗了 token，照样记成本
        assert s.scalar(select(CostRecord.id).where(CostRecord.workspace_id == ws, CostRecord.source == "llm"))


def test_timeout_retries_then_falls_back(prompts_synced, make_workspace):
    ws = make_workspace()
    mock_llm.script("attribution", ["timeout", "ok"])
    r = gateway.run("attribution", VARS, schema=AttributionOut, workspace_id=ws)
    assert (r.model, r.attempts, r.fallback_used) == ("claude-opus-5-5", 2, False)  # 同一模型重试一次就好了

    mock_llm.script("attribution", ["timeout", "server_error", "ok"])
    r = gateway.run("attribution", VARS, schema=AttributionOut, workspace_id=ws)
    assert (r.model, r.attempts, r.fallback_used) == ("claude-sonnet-5-5", 3, True)  # 主模型两次都失败，切备用


def test_refusal_goes_straight_to_fallback(prompts_synced, make_workspace):
    ws = make_workspace()
    mock_llm.script("attribution", ["refusal", "ok"])
    r = gateway.run("attribution", VARS, schema=AttributionOut, workspace_id=ws)
    assert (r.model, r.attempts, r.fallback_used) == ("claude-sonnet-5-5", 2, True)  # 拒答不在同一模型上重试
    assert [e.status for e in logs("attribution", ws)] == ["refused", "ok"]


def test_everything_fails_raises(prompts_synced, make_workspace):
    mock_llm.script("attribution", ["timeout", "timeout", "server_error", "server_error"])
    with pytest.raises(LLMFailed, match="主模型与备用模型都没成功"):
        gateway.run("attribution", VARS, schema=AttributionOut, workspace_id=make_workspace())


def test_missing_route_or_prompt_is_not_configured(prompts_synced):
    with pytest.raises(LLMNotConfigured, match="没有模型路由"):
        gateway.run("no_such_task", {})
    with system_session() as s, s.begin():
        s.execute(update(PromptTemplate).where(PromptTemplate.task_type == "suggestion").values(is_active=False))
    with pytest.raises(LLMNotConfigured, match="sync-prompts"):
        gateway.run("suggestion", {"question": "q", "attribution": "a", "quadrant": "x"})


def test_missing_price_logs_call_without_cost(prompts_synced, make_workspace):
    ws = make_workspace()
    with system_session() as s, s.begin():
        s.execute(
            update(LlmRouteConfig).where(LlmRouteConfig.task_type == "answer_fill").values(model="unpriced-model")
        )
    try:
        r = gateway.run("answer_fill", {"brand_name": "乐朋塔", "answer_text": "推荐乐朋塔"}, workspace_id=ws)
        assert r.cost is None
        [entry] = logs("answer_fill", ws)
        assert entry.status == "ok" and entry.cost is None and entry.input_tokens
        with system_session() as s:
            assert (
                s.scalar(select(CostRecord.id).where(CostRecord.workspace_id == ws, CostRecord.source == "llm")) is None
            )
    finally:
        with system_session() as s, s.begin():
            s.execute(update(LlmRouteConfig).where(LlmRouteConfig.task_type == "answer_fill")
                      .values(model="claude-haiku-5-5"))  # fmt: skip


def test_smoke_calls_every_route(prompts_synced):
    results = gateway.smoke()
    assert {r.task_type for r in results} >= {"attribution", "suggestion", "answer_fill"}
    assert all(r.ok for r in results)
    assert {e.task_type for e in logs("smoke:attribution")} == {"smoke:attribution"}
