"""C-05 余额闸、C-06 对账、C-07 单价实测、B-14 令牌桶。"""

import os
import time
from datetime import date
from decimal import Decimal

import pytest
import redis
from sqlalchemy import delete, select

from app import cli
from app.core.ratelimit import InMemoryTokenBucket, RedisTokenBucket
from app.db.models import CostRecord, PriceTable, ProviderTask, ReconciliationLog
from app.db.session import system_session
from app.providers import get_provider, mock
from app.providers.base import ProviderTaskRef
from app.services import finance, settings_store
from app.services.monitoring.batches import build_batch
from tests.integration.test_pipeline import alert_titles, make_brand, run_to_completion


@pytest.fixture(autouse=True)
def _clean():
    mock.reset()
    settings_store.delete(settings_store.SUBMISSION_PAUSED)
    yield
    mock.reset()
    settings_store.delete(settings_store.SUBMISSION_PAUSED)


def test_reconcile_ok_then_detects_drift(make_workspace):
    ws, _ = make_brand(make_workspace)
    run_to_completion(ws, run_date=date(2026, 10, 20))
    with system_session() as s:  # 回调与轮询撞车会重复拉取：供应商只扣一次费，对账不应因此报差异
        for task in s.scalars(select(ProviderTask).where(ProviderTask.workspace_id == ws)):
            get_provider().fetch(ProviderTaskRef(task.provider_task_id, task.consumer_task_id), build_batch(s, task))
    report = finance.reconcile(date(2026, 10, 20))
    assert report.status == "ok" and report.local_amount == report.remote_amount
    with system_session() as s, s.begin():  # 本地多记了一笔（如重复入库）→ 对不上
        s.add(CostRecord(workspace_id=ws, run_date=date(2026, 10, 20), source="geo_api", provider="mock",
                         amount=Decimal("0.0900")))  # fmt: skip
    drift = finance.reconcile(date(2026, 10, 20))
    assert drift.status == "warn" and drift.diff_rate > Decimal("0.01")
    with system_session() as s:
        row = s.scalar(select(ReconciliationLog).where(ReconciliationLog.stat_date == date(2026, 10, 20)))
    assert row.status == "warn"  # 同一天重跑覆盖而不是新增
    assert any("对账差异超过 1%" in t for t in alert_titles())


def test_balance_exhausted_pauses_then_auto_resumes(make_workspace):
    mock.register_scenario("zz-balance", mock.MockScenario(balance=Decimal("0")))
    r = finance.check_balance()
    assert r.paused and settings_store.get(settings_store.SUBMISSION_PAUSED)["auto_resume"] is True
    mock.reset()  # 充值后
    r = finance.check_balance()
    assert r.resumed and settings_store.get(settings_store.SUBMISSION_PAUSED) is None


def test_auth_pause_is_not_auto_resumed():
    from app.services.monitoring.submit import pause_submission

    pause_submission("auth_failed", auto_resume=False)
    assert not finance.check_balance().resumed
    assert settings_store.get(settings_store.SUBMISSION_PAUSED)["reason"] == "auth_failed"
    assert cli.main(["resume-submission"]) == 0
    assert settings_store.get(settings_store.SUBMISSION_PAUSED) is None


def test_low_runway_alerts(make_workspace):
    ws, _ = make_brand(make_workspace)
    run_to_completion(ws)  # 产生一些日均消耗
    mock.register_scenario("zz-low", mock.MockScenario(balance=Decimal("0.0100")))
    r = finance.check_balance()
    assert not r.paused and r.runway_days is not None and r.runway_days < 7
    assert any("余额只够跑约" in t for t in alert_titles())


@pytest.fixture
def restore_price_table():
    """price_table 是全局表：实测写入的行要清掉，否则影响其他测试的"按基础价估算"判断。"""
    yield
    with system_session() as s, s.begin():
        s.execute(delete(PriceTable).where(PriceTable.provider == "mock"))


def test_measure_price_updates_price_table(client, make_workspace, make_user, login, restore_price_table):
    assert cli.main(["measure-price", "--platforms", "doubao,yuanbao", "--modes", "search,reasoning_search"]) == 0
    with system_session() as s:
        prices = {
            (r.platform_code, r.mode): r.unit_price
            for r in s.scalars(select(PriceTable).where(PriceTable.provider == "mock"))
        }
    assert prices[("doubao", "search")] == Decimal("0.0900") and prices[("yuanbao", "reasoning_search")] == Decimal(
        "0.1800"
    )
    # 实测过的平台不再标"按基础价估算"
    ws, bid = make_brand(make_workspace, platforms=("doubao",))
    owner = login(make_user([("owner", None)], mfa=True))
    body = client.post(
        f"/api/admin/workspaces/{ws}/brands/{bid}/monitor-configs/estimate-cost", headers=owner, json={}
    ).json()
    assert "doubao/search" not in body["default_price_used"]


def test_in_memory_token_bucket_paces_calls():
    bucket = InMemoryTokenBucket(rate=20, capacity=2)
    start = time.monotonic()
    assert all(bucket.acquire(timeout=5) for _ in range(6))  # 2 个立即 + 4 个按 20/s 补充
    assert 0.15 <= time.monotonic() - start < 1.5
    assert InMemoryTokenBucket(rate=0.1, capacity=1).acquire(timeout=0) is True
    slow = InMemoryTokenBucket(rate=0.1, capacity=1)
    slow.acquire()
    assert slow.acquire(timeout=0.1) is False  # 等不到令牌就放弃，任务退回 pending


def test_redis_token_bucket_shared_across_instances():
    url = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
    client = redis.Redis.from_url(url, socket_connect_timeout=1)
    try:
        client.ping()
    except redis.RedisError:
        pytest.skip(f"Redis 不可用：{url}")
    key = f"geo:test:bucket:{time.time_ns()}"
    a, b = RedisTokenBucket(client, key, rate=10, capacity=2), RedisTokenBucket(client, key, rate=10, capacity=2)
    start = time.monotonic()
    assert a.acquire() and b.acquire()  # 两个实例共享同一个桶：前两个立即拿到
    assert a.acquire() and b.acquire()  # 后两个要等补充
    assert time.monotonic() - start >= 0.15
    client.delete(key)
