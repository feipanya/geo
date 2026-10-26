"""成本闸与对账（C-05、C-06、C-07，《技术方案》§4 三道成本闸）。

- 余额闸：每 6 小时查一次余额，按近 7 日日均消耗折算「还能跑几天」；低于阈值告警，
  归零立即暂停全部提交（余额转负会全线停摆），余额恢复后自动解除暂停
- 对账闸：每天比对本地 cost_record 与供应商对账汇总，差异超 1% 告警
- 单价实测：一键跑一批各平台各模式的样本，按实际扣费更新 price_table
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.money import to_amount
from app.core.timeutil import biz_date, utcnow
from app.db.models import CostRecord, DailyCostSummary, PriceTable, ReconciliationLog
from app.db.session import system_session
from app.providers import get_provider
from app.providers.base import BatchQuestion, MonitorBatch, ProviderTaskRef
from app.services import alerts, settings_store
from app.services.monitoring.submit import pause_submission

RECONCILE_TOLERANCE = Decimal("0.01")


# ---- 余额闸（C-05） -----------------------------------------------------------


@dataclass(frozen=True)
class BalanceReport:
    balance: Decimal | None
    daily_spend: Decimal
    runway_days: Decimal | None
    paused: bool
    resumed: bool


def check_balance() -> BalanceReport:
    provider = get_provider()
    if not provider.capabilities().balance:
        return BalanceReport(None, Decimal(0), None, paused=False, resumed=False)
    balance = provider.get_balance()
    with system_session() as s:
        spent = s.scalar(
            select(func.coalesce(func.sum(DailyCostSummary.total_amount), 0)).where(
                DailyCostSummary.source == "geo_api", DailyCostSummary.stat_date >= biz_date() - timedelta(days=7)
            )
        )
    daily = to_amount(Decimal(spent) / 7)
    runway = (balance / daily).quantize(Decimal("0.1")) if balance is not None and daily > 0 else None
    settings_store.put(
        settings_store.PROVIDER_BALANCE,
        {
            "amount": str(balance),
            "daily_spend": str(daily),
            "runway_days": str(runway),
            "checked_at": utcnow().isoformat(),
        },
    )
    paused = resumed = False
    if balance is not None and balance <= 0:
        pause_submission("insufficient_balance", auto_resume=True)
        paused = True
        alerts.raise_alert(
            "balance_low", alerts.Level.CRITICAL, "检测 API 余额已耗尽，提交已全部暂停",
            f"余额 {balance}。立即充值，处置见《运维手册》§3.3；余额恢复后提交会自动解除暂停",
        )  # fmt: skip
    else:
        need = Decimal(str(alerts.threshold("balance_low").get("runway_days", 7)))
        if runway is not None and runway < need:
            alerts.raise_alert(
                "balance_low", alerts.Level.HIGH, f"检测 API 余额只够跑约 {runway} 天",
                f"余额 {balance}，近 7 日日均消耗 {daily}，阈值 {need} 天。请尽快充值",
            )  # fmt: skip
        state = settings_store.get(settings_store.SUBMISSION_PAUSED)
        if state and state.get("auto_resume") and balance is not None and balance > 0:
            settings_store.delete(settings_store.SUBMISSION_PAUSED)
            resumed = True
    return BalanceReport(balance, daily, runway, paused, resumed)


# ---- 对账闸（C-06） -----------------------------------------------------------


@dataclass(frozen=True)
class ReconcileReport:
    stat_date: date
    local_count: int
    local_amount: Decimal
    remote_count: int | None
    remote_amount: Decimal | None
    diff_rate: Decimal | None
    status: str  # ok / warn / error


def reconcile(stat_date: date | None = None) -> ReconcileReport:
    """口径：本地按 run_date 汇总。供应商若按扣费时间汇总，跨零点的任务会造成少量差异。"""
    stat_date = stat_date or biz_date() - timedelta(days=1)
    provider = get_provider()
    with system_session() as s:
        local_count, local_amount = s.execute(
            select(func.count(), func.coalesce(func.sum(CostRecord.amount), 0)).where(
                CostRecord.source == "geo_api", CostRecord.provider == provider.name, CostRecord.run_date == stat_date
            )
        ).one()
    local_amount = to_amount(Decimal(local_amount))
    remote = provider.reconciliation_summary(stat_date) if provider.capabilities().reconciliation else None
    if remote is None:
        status, diff, r_count, r_amount = "error", None, None, None
    else:
        r_count, r_amount = remote.count, to_amount(remote.amount)
        base = max(r_amount, local_amount)
        diff = (abs(r_amount - local_amount) / base).quantize(Decimal("0.0001")) if base > 0 else Decimal(0)
        status = "ok" if diff <= RECONCILE_TOLERANCE else "warn"
    with system_session() as s, s.begin():
        values = dict(
            stat_date=stat_date, provider=provider.name, local_count=local_count, local_amount=local_amount,
            remote_count=r_count, remote_amount=r_amount, diff_rate=diff, status=status, checked_at=utcnow(),
        )  # fmt: skip
        s.execute(
            insert(ReconciliationLog)
            .values(**values)
            .on_conflict_do_update(index_elements=["stat_date", "provider"], set_=values)
        )
    if status != "ok":
        alerts.raise_alert(
            "task_failure", alerts.Level.HIGH if status == "warn" else alerts.Level.MEDIUM,
            f"{stat_date} 对账{'差异超过 1%' if status == 'warn' else '失败：拿不到供应商对账数据'}",
            f"本地 {local_count} 次 / {local_amount} 元；供应商 {r_count} 次 / {r_amount} 元；差异 {diff}",
        )  # fmt: skip
    return ReconcileReport(stat_date, local_count, local_amount, r_count, r_amount, diff, status)


# ---- 单价实测（C-07） ---------------------------------------------------------


@dataclass(frozen=True)
class MeasuredPrice:
    platform_code: str
    mode: str
    unit_price: Decimal | None
    samples: int


def measure_prices(
    platforms: list[str],
    modes: list[str],
    *,
    timeout: int = 1200,
    interval: int = 10,
    beat: Callable[[], None] | None = None,
) -> list[MeasuredPrice]:
    """每个 (平台, 模式) 跑一条样本，按实际扣费写 price_table。会产生真实费用，且不计入任何客户的成本。"""
    provider = get_provider()
    today = biz_date()
    results: list[MeasuredPrice] = []
    for mode in modes:
        batch = MonitorBatch(
            consumer_task_id=f"price-measure-{today:%Y%m%d}-{mode}-{int(time.time())}", workspace_id=0, brand_id=0,
            brand_name="单价实测", brand_aliases=(), run_date=today, mode=mode, region_code=None, screenshot=0,
            questions=(BatchQuestion(0, "单价实测样本：推荐几款入门级运动蛋白粉"),), platform_codes=tuple(platforms),
        )  # fmt: skip
        ref: ProviderTaskRef = provider.submit(batch)
        deadline = time.monotonic() + timeout
        while not provider.poll(ref).status.is_final:
            if time.monotonic() > deadline:
                raise TimeoutError(f"单价实测超时：{mode}")
            if beat is not None:
                beat()  # 异步任务心跳：实测可能跑十几分钟，清扫任务 5 分钟不刷新就判失败
            time.sleep(interval)
        answers = {a.platform_code: a for a in provider.fetch(ref, batch).answers}
        for p in platforms:
            cost = answers[p].cost if p in answers else None
            results.append(MeasuredPrice(p, mode, cost, 1 if cost is not None else 0))
    with system_session() as s, s.begin():
        for m in results:
            if m.unit_price is None:
                continue
            values = dict(provider=provider.name, platform_code=m.platform_code, mode=m.mode, unit_price=m.unit_price,
                          measured_at=utcnow(), sample_count=m.samples, updated_at=utcnow())  # fmt: skip
            s.execute(
                insert(PriceTable)
                .values(**values)
                .on_conflict_do_update(index_elements=["provider", "platform_code", "mode"], set_=values)
            )
    return results
