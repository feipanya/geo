"""成本：单价、预估（C-03）、配额用量（C-04）。金额全程 Decimal（I-07）。"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.money import to_amount
from app.core.timeutil import biz_date, month_start
from app.db.models import CostRecord, MonitorConfig, PlatformDict, PriceTable, Question, Workspace
from app.services.monitoring import rules

# price_table 还没有实测值时的兜底（《技术方案》§4 的基础价）；预估结果会标注用了兜底
DEFAULT_PRICES = {"search": Decimal("0.0900"), "reasoning_search": Decimal("0.1800")}


@dataclass
class PriceBook:
    provider: str
    prices: dict[tuple[str, str], Decimal]
    used_default: set[tuple[str, str]] = field(default_factory=set)

    def unit_price(self, platform_code: str, mode: str) -> Decimal:
        key = (platform_code, mode)
        if key in self.prices:
            return self.prices[key]
        self.used_default.add(key)
        return DEFAULT_PRICES[mode]


def load_price_book(s: Session, provider: str) -> PriceBook:
    rows = s.execute(
        select(PriceTable.platform_code, PriceTable.mode, PriceTable.unit_price).where(PriceTable.provider == provider)
    )
    return PriceBook(provider=provider, prices={(p, m): price for p, m, price in rows})


def platform_reasoning_support(s: Session) -> dict[str, bool]:
    return dict(s.execute(select(PlatformDict.code, PlatformDict.supports_reasoning)).all())


@dataclass(frozen=True)
class TierEstimate:
    tier: str
    calls: int
    cost: Decimal
    question_count: int
    platform_count: int
    runs_per_month: int
    reasoning_calls: int


def estimate_monthly(
    s: Session, brand_id: int, provider: str, configs: list[MonitorConfig] | None = None
) -> tuple[list[TierEstimate], PriceBook]:
    """按「活跃问题 × 平台 × 每月运行次数」逐题计算，深度模式按题升级（与入队切批同一套规则）。"""
    if configs is None:
        configs = list(
            s.scalars(select(MonitorConfig).where(MonitorConfig.brand_id == brand_id, MonitorConfig.is_active))
        )
    book = load_price_book(s, provider)
    supports = platform_reasoning_support(s)
    out = []
    for cfg in sorted(configs, key=lambda c: rules.TIERS.index(c.tier)):
        questions = list(
            s.scalars(
                select(Question).where(
                    Question.brand_id == brand_id,
                    Question.tier == cfg.tier,
                    Question.is_active,
                    Question.deleted_at.is_(None),
                )
            )
        )
        platforms = rules.expand_platforms(cfg.platform_codes, cfg.dual_device)
        runs = rules.runs_per_month(cfg.frequency_type, cfg.frequency_detail)
        calls, reasoning, cost = 0, 0, Decimal(0)
        for q in questions:
            for p in platforms:
                mode = rules.effective_mode(
                    use_reasoning=q.use_reasoning,
                    tier_mode=cfg.mode,
                    platform_supports_reasoning=supports.get(p, True),
                )
                calls += runs
                reasoning += runs if mode == "reasoning_search" else 0
                cost += book.unit_price(p, mode) * runs
        out.append(TierEstimate(cfg.tier, calls, to_amount(cost), len(questions), len(platforms), runs, reasoning))
    return out, book


def month_calls_used(s: Session, workspace_id: int, today: date | None = None) -> int:
    """本月已发生的检测次数（以入库的结果计，C-04 配额闸的口径）。"""
    start = month_start(today or biz_date())
    return (
        s.scalar(
            select(func.count())
            .select_from(CostRecord)
            .where(
                CostRecord.workspace_id == workspace_id,
                CostRecord.source == "geo_api",
                CostRecord.run_date >= start,
            )
        )
        or 0
    )


def workspace_quota(s: Session, workspace_id: int) -> tuple[int | None, str]:
    row = s.execute(select(Workspace.monthly_quota, Workspace.quota_action).where(Workspace.id == workspace_id)).one()
    return row[0], row[1]
