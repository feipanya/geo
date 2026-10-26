"""检测管道端到端（MockProvider + 故障注入），对应《功能需求清单》§J 的 M1 验收门槛。"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update

from app.core.storage import get_storage
from app.core.timeutil import utcnow
from app.db.models import (
    AlertLog,
    AnswerBrandRanking,
    AnswerReference,
    Brand,
    BrandAlias,
    Competitor,
    CostRecord,
    DailyCostSummary,
    MonitorConfig,
    PlatformDict,
    ProviderSubtask,
    ProviderTask,
    Question,
    RawAnswer,
    Workspace,
)
from app.db.session import system_session
from app.providers import mock
from app.providers.base import ProviderBalanceError, ProviderParamError, ProviderServerError, TaskStatus
from app.services import settings_store
from app.services.monitoring import polling, scheduling, screenshots, submit

RUN = date(2026, 10, 12)


@pytest.fixture(autouse=True)
def _clean_mock():
    mock.reset()
    settings_store.delete(settings_store.SUBMISSION_PAUSED)
    yield
    mock.reset()
    settings_store.delete(settings_store.SUBMISSION_PAUSED)


def make_brand(make_workspace, *, questions=3, platforms=("doubao", "deepseek"), tier="core", quota=None,
               quota_action="alert", frequency="daily", detail=None, reasoning_ids=()):  # fmt: skip
    ws = make_workspace()
    with system_session() as s, s.begin():
        w = s.get(Workspace, ws)
        w.status, w.monthly_quota, w.quota_action = "active", quota, quota_action
        brand = Brand(workspace_id=ws, name="乐朋塔")
        s.add(brand)
        s.flush()
        s.add(BrandAlias(workspace_id=ws, brand_id=brand.id, alias="Lebonta"))
        s.add(Competitor(workspace_id=ws, brand_id=brand.id, name="竞品甲"))
        qs = [
            Question(workspace_id=ws, brand_id=brand.id, text=f"问题{i}", tier=tier, use_reasoning=i in reasoning_ids)
            for i in range(questions)
        ]
        s.add_all(qs)
        s.add(MonitorConfig(workspace_id=ws, brand_id=brand.id, tier=tier, platform_codes=list(platforms),
                            mode="search", frequency_type=frequency, frequency_detail=detail))  # fmt: skip
        s.flush()
        return ws, brand.id


def tasks_of(ws):
    with system_session() as s:
        return list(s.scalars(select(ProviderTask).where(ProviderTask.workspace_id == ws).order_by(ProviderTask.id)))


def count(model, ws):
    with system_session() as s:
        return s.scalar(select(func.count()).select_from(model).where(model.workspace_id == ws))


def alert_titles(ws=None):
    with system_session() as s:
        q = select(AlertLog.title)
        q = q.where(AlertLog.workspace_id == ws) if ws else q
        return list(s.scalars(q))


def run_to_completion(ws, run_date=RUN, tier="core"):
    result = scheduling.enqueue(tier, run_date, workspace_id=ws)
    for tid in result.created_task_ids:
        assert submit.submit_task(tid) is submit.Outcome.SUBMITTED
        polling.poll_task(tid)
    return result


# ---- 正常路径 --------------------------------------------------------------


def test_happy_path_polling_only(make_workspace):
    """回调全部丢失（这里根本没有回调），只靠轮询也能拿全结果。"""
    ws, _ = make_brand(make_workspace)
    run_to_completion(ws)
    [task] = tasks_of(ws)
    assert task.status == "completed" and task.subtask_count == 6
    assert count(RawAnswer, ws) == 6
    assert count(CostRecord, ws) == 6
    assert task.actual_cost == Decimal("0.5400")  # 6 × search 0.09
    with system_session() as s:
        summary = s.scalar(select(DailyCostSummary).where(DailyCostSummary.workspace_id == ws))
        assert summary.call_count == 6 and summary.total_amount == Decimal("0.5400")
        # URL 规范化：公众号只留定位参数；知乎去掉 UTM
        urls = set(s.scalars(select(AnswerReference.url_normalized).where(AnswerReference.workspace_id == ws)))
        assert any(u.startswith("https://mp.weixin.qq.com/s?__biz=") and "chksm" not in u for u in urls)
        assert all("utm_" not in u for u in urls)
        cited = s.scalar(select(func.count()).select_from(AnswerReference).where(
            AnswerReference.workspace_id == ws, AnswerReference.is_cited))  # fmt: skip
        assert cited == 6 * 3
        # 品牌识别：本品与已知竞品
        own = set(s.scalars(select(AnswerBrandRanking.brand_name).where(
            AnswerBrandRanking.workspace_id == ws, AnswerBrandRanking.is_own)))  # fmt: skip
        comp = set(s.scalars(select(AnswerBrandRanking.brand_name).where(
            AnswerBrandRanking.workspace_id == ws, AnswerBrandRanking.is_known_competitor)))  # fmt: skip
        assert own <= {"乐朋塔"} and comp == {"竞品甲"}


def test_screenshots_transferred_with_deterministic_keys(make_workspace):
    ws, _ = make_brand(make_workspace, questions=1, platforms=("doubao",))
    run_to_completion(ws)
    with system_session() as s:
        ra = s.scalar(select(RawAnswer).where(RawAnswer.workspace_id == ws))
    assert ra.screenshot_oss_key is None  # 入库与转存解耦
    assert screenshots.transfer(ra.id, ra.run_date) is True
    with system_session() as s:
        key = s.get(RawAnswer, (ra.id, ra.run_date)).screenshot_oss_key
    assert key == f"screenshots/{ws}/202610/{ra.provider_subtask_id}.png"
    assert get_storage().read(key).startswith(b"\x89PNG")
    assert screenshots.transfer(ra.id, ra.run_date) is False  # 已转存，不重复


# ---- 幂等 ------------------------------------------------------------------


def test_enqueue_twice_creates_no_duplicates(make_workspace):
    ws, _ = make_brand(make_workspace, questions=120)
    first = scheduling.enqueue("core", RUN, workspace_id=ws)
    second = scheduling.enqueue("core", RUN, workspace_id=ws)
    assert len(first.created_task_ids) == 3  # 120 题 → 50 / 50 / 20
    assert second.created_task_ids == [] and second.skipped_existing == 3
    ids = [t.consumer_task_id for t in tasks_of(ws)]
    assert ids == [f"{ws}-{t.brand_id}-20261012-core-{i}" for i, t in zip((1, 2, 3), tasks_of(ws), strict=True)]


def test_duplicate_fetch_and_callback_do_not_double_count(client, make_workspace):
    ws, _ = make_brand(make_workspace)
    [tid] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    submit.submit_task(tid)
    first = polling.fetch_task(tid)
    with system_session() as s, s.begin():  # 模拟回调与轮询撞车：任务状态还没来得及更新
        s.execute(update(ProviderTask).where(ProviderTask.id == tid).values(status="processing"))
    second = polling.fetch_task(tid)
    assert first.ingested == 6 and second.ingested == 0 and second.duplicates == 6
    [task] = tasks_of(ws)
    secret = "cb-secret-" + "s" * 32
    for _ in range(2):  # 重复回调
        assert client.post(f"/hook/mlzs/{secret}", json={"taskId": task.provider_task_id}).status_code == 200
    assert count(RawAnswer, ws) == 6 and count(CostRecord, ws) == 6


def test_callback_with_wrong_secret_is_404(client):
    assert client.post("/hook/mlzs/wrong-secret", json={"taskId": "mock-1-x"}).status_code == 404


# ---- 故障注入 ---------------------------------------------------------------


def test_submit_timeout_then_lookup_recovers_without_resubmitting(make_workspace):
    ws, bid = make_brand(make_workspace)
    mock.register_scenario(f"{ws}-", mock.MockScenario(timeout_but_accepted=True))
    [tid] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    assert submit.submit_task(tid) is submit.Outcome.RETRY_LATER
    accepted = mock.MockProvider().find_by_consumer_task_id(f"{ws}-{bid}-20261012-core-1")
    assert tasks_of(ws)[0].error_code == "submit_timeout"
    assert submit.submit_task(tid) is submit.Outcome.RECOVERED  # 先查后重试：查到了就补记
    task = tasks_of(ws)[0]
    assert task.status == "submitted" and task.provider_task_id == accepted.provider_task_id


def test_server_errors_back_off_then_go_dead(make_workspace):
    ws, _ = make_brand(make_workspace)
    mock.register_scenario(f"{ws}-", mock.MockScenario(submit_errors=[ProviderServerError("500001")] * 5))
    [tid] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    outcomes = [submit.submit_task(tid) for _ in range(5)]
    assert outcomes[:4] == [submit.Outcome.RETRY_LATER] * 4 and outcomes[4] is submit.Outcome.DEAD
    assert tasks_of(ws)[0].status == "dead"
    assert any("已转 dead" in t for t in alert_titles(ws))


def test_backoff_gates_resubmission(make_workspace):
    ws, _ = make_brand(make_workspace)
    mock.register_scenario(f"{ws}-", mock.MockScenario(submit_errors=[ProviderServerError("500001")]))
    [tid] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    submit.submit_task(tid)
    assert tid not in submit.due_for_submit()  # 退避期内不重投
    with system_session() as s, s.begin():
        s.execute(update(ProviderTask).where(ProviderTask.id == tid).values(updated_at=utcnow() - timedelta(minutes=2)))
    assert tid in submit.due_for_submit()


def test_param_error_fails_without_retry(make_workspace):
    ws, _ = make_brand(make_workspace)
    mock.register_scenario(f"{ws}-", mock.MockScenario(submit_errors=[ProviderParamError("400001 参数校验失败")]))
    [tid] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    assert submit.submit_task(tid) is submit.Outcome.FAILED
    assert tasks_of(ws)[0].status == "failed" and tid not in submit.due_for_submit()
    assert any("被供应商拒绝" in t for t in alert_titles(ws))


def test_insufficient_balance_pauses_everything(make_workspace):
    ws, _ = make_brand(make_workspace)
    ws2, _ = make_brand(make_workspace)
    mock.register_scenario(f"{ws}-", mock.MockScenario(submit_errors=[ProviderBalanceError("余额不足")]))
    [t1] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    [t2] = scheduling.enqueue("core", RUN, workspace_id=ws2).created_task_ids
    assert submit.submit_task(t1) is submit.Outcome.PAUSED
    assert submit.submit_task(t2) is submit.Outcome.PAUSED  # 其他客户也停：余额转负全线停摆
    assert tasks_of(ws)[0].status == "pending" and tasks_of(ws2)[0].status == "pending"
    settings_store.delete(settings_store.SUBMISSION_PAUSED)
    assert submit.submit_task(t2) is submit.Outcome.SUBMITTED


def test_partial_completion_records_failed_subtasks(make_workspace):
    ws, _ = make_brand(make_workspace)
    mock.register_scenario(f"{ws}-", mock.MockScenario(fail_platforms=frozenset({"deepseek"})))
    run_to_completion(ws)
    [task] = tasks_of(ws)
    assert task.status == "partial_completed" and count(RawAnswer, ws) == 3
    with system_session() as s:
        failed = s.scalar(select(func.count()).select_from(ProviderSubtask).where(
            ProviderSubtask.provider_task_id == task.id, ProviderSubtask.status == "failed"))  # fmt: skip
    assert failed == 3


def test_stuck_task_times_out_then_dead_and_can_be_retried(make_workspace):
    ws, _ = make_brand(make_workspace)
    mock.register_scenario(f"{ws}-", mock.MockScenario(poll_status=TaskStatus.PROCESSING))
    [tid] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    submit.submit_task(tid)
    assert polling.poll_task(tid).status == "processing"
    with system_session() as s, s.begin():
        s.execute(update(ProviderTask).where(ProviderTask.id == tid).values(timeout_at=utcnow() - timedelta(minutes=1)))
    assert polling.poll_task(tid).status == "timeout"  # 超时后先强制重查一次
    assert polling.poll_task(tid).status == "dead"
    mock.reset()  # 供应商那边终于跑完了
    assert polling.retry_task(tid) == "repoll"
    assert polling.poll_task(tid).status == "completed" and count(RawAnswer, ws) == 6


def test_stale_claim_is_reset_and_looks_up_first(make_workspace):
    ws, _ = make_brand(make_workspace)
    [tid] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    with system_session() as s, s.begin():  # 认领后进程崩溃
        s.execute(update(ProviderTask).where(ProviderTask.id == tid).values(
            status="submitting", updated_at=utcnow() - timedelta(minutes=10)))  # fmt: skip
    assert submit.reset_stale_claims() >= 1
    task = tasks_of(ws)[0]
    assert task.status == "pending" and task.error_code == "submit_timeout"


def test_concurrent_submit_claims_only_once(make_workspace):
    ws, _ = make_brand(make_workspace)
    [tid] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    assert submit.submit_task(tid) is submit.Outcome.SUBMITTED
    assert submit.submit_task(tid) is submit.Outcome.SKIPPED  # 立即投递与轮询撞车：后到者不再提交


# ---- 调度与配额 --------------------------------------------------------------


def test_frequency_due_rules(make_workspace):
    ws, _ = make_brand(make_workspace, tier="important", frequency="weekly", detail={"weekdays": [1, 4]})
    assert scheduling.enqueue("important", date(2026, 10, 13), workspace_id=ws).created_task_ids == []  # 周二
    assert len(scheduling.enqueue("important", date(2026, 10, 12), workspace_id=ws).created_task_ids) == 1  # 周一


def test_reasoning_question_split_by_platform_support(make_workspace):
    ws, _ = make_brand(make_workspace, questions=2, platforms=("doubao", "deepseek"), reasoning_ids=(0,))
    set_reasoning_support("deepseek", False)
    try:
        scheduling.enqueue("core", RUN, workspace_id=ws)
        with system_session() as s:
            modes = sorted(
                s.execute(
                    select(ProviderSubtask.mode, func.count())
                    .join(ProviderTask, ProviderTask.id == ProviderSubtask.provider_task_id)
                    .where(ProviderTask.workspace_id == ws)
                    .group_by(ProviderSubtask.mode)
                ).all()
            )
        assert modes == [("reasoning_search", 1), ("search", 3)]  # 深度题在 deepseek 上降级为 search
    finally:
        set_reasoning_support("deepseek", True)


def set_reasoning_support(code: str, value: bool) -> None:
    with system_session() as s, s.begin():
        s.execute(update(PlatformDict).where(PlatformDict.code == code).values(supports_reasoning=value))


def test_quota_stop_blocks_and_alerts(make_workspace):
    ws, _ = make_brand(make_workspace, quota=5, quota_action="stop")  # 本次需要 6 次
    result = scheduling.enqueue("core", RUN, workspace_id=ws)
    assert result.created_task_ids == [] and result.skipped_by_quota
    assert any("配额触顶" in t for t in alert_titles(ws))


def test_quota_downgrade_keeps_core_drops_others(make_workspace):
    ws, bid = make_brand(make_workspace, quota=1, quota_action="downgrade")
    with system_session() as s, s.begin():
        s.add(Question(workspace_id=ws, brand_id=bid, text="重要问题", tier="important"))
        s.add(MonitorConfig(workspace_id=ws, brand_id=bid, tier="important", platform_codes=["doubao"],
                            mode="search", frequency_type="daily"))  # fmt: skip
    assert len(scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids) == 1
    assert scheduling.enqueue("important", RUN, workspace_id=ws).created_task_ids == []


def test_run_now_api_uses_manual_suffix_and_audits(client, make_workspace, make_user, login):
    ws, bid = make_brand(make_workspace)
    headers = login(make_user([("operator", ws)]))
    url = f"/api/admin/workspaces/{ws}/brands/{bid}/monitor/run-now"
    assert client.post(url, headers=headers, json={"tier": "core"}).json()["created_tasks"] == 1
    assert client.post(url, headers=headers, json={"tier": "core"}).json()["created_tasks"] == 1
    ids = [t.consumer_task_id for t in tasks_of(ws)]
    assert ids[0].endswith("-m1") and ids[1].endswith("-m2")
    assert all(t.status == "submitted" for t in tasks_of(ws))  # 投递即提交（测试环境同步执行）
