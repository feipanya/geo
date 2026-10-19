"""指标口径与统计规则（《技术方案》§9）——全系统唯一实现，看板、总览、运营中心、报告、告警共用。

- 判定值一律取 answer_effective 视图（人工校正值优先）
- 有效回答 = 已入库的回答；失败与未拉回的不进分母。同时给出计划数 m，完成率 < 90% 标「数据不完整」
- 对照组（control）不并入客户指标，单独作为基线
- 跨问题、跨平台汇总按回答等权
- 环比默认 7 日滚动（近 7 日 vs 前 7 日），「显著变化」= 两窗口样本都 ≥ min_samples、
  两比例 z 检验 |z| ≥ min_z、变化幅度 ≥ min_change_pp 个百分点，阈值取 alert_rule.mention_drop
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import Boolean, Date, Integer, Text, func, select, table
from sqlalchemy import column as sa_column
from sqlalchemy.orm import Session

from app.core.timeutil import biz_date
from app.db.models import ProviderSubtask, ProviderTask, Question, RawAnswer
from app.services import alerts, settings_store

# answer_effective 是视图，没有 ORM 模型；用轻量 table() 描述它的列
answer_effective = table(
    "answer_effective",
    sa_column("id", Integer), sa_column("workspace_id", Integer), sa_column("run_date", Date),
    sa_column("brand_id", Integer), sa_column("question_id", Integer), sa_column("provider", Text),
    sa_column("provider_version", Text), sa_column("platform_code", Text), sa_column("mode", Text),
    sa_column("region_code", Text), sa_column("mention_position", Integer), sa_column("sentiment", Text),
    sa_column("is_corrected", Boolean),
)  # fmt: skip
AE = answer_effective.c

CUSTOMER_TIERS = ("core", "important", "longtail")
COMPLETION_OK = 0.9
SENTIMENTS = ("positive", "neutral", "negative")
DEFAULT_THRESHOLD = {"window_days": 7, "min_samples": 30, "min_z": 2, "min_change_pp": 5}
GROUPABLE = {"run_date": AE.run_date, "platform_code": AE.platform_code, "tier": Question.tier,
             "question_id": AE.question_id}  # fmt: skip


@dataclass(frozen=True)
class Filters:
    brand_id: int
    start: date
    end: date
    tiers: tuple[str, ...] = CUSTOMER_TIERS  # 默认不含对照组
    platforms: tuple[str, ...] | None = None
    question_id: int | None = None

    def shifted(self, days: int) -> "Filters":
        return Filters(self.brand_id, self.start - timedelta(days=days), self.end - timedelta(days=days),
                       self.tiers, self.platforms, self.question_id)  # fmt: skip

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


@dataclass
class Counts:
    """一组回答的计数。比率都由计数现算，汇总时直接相加，不对比率求平均。"""

    n: int = 0  # 有效回答
    planned: int = 0  # 计划（子任务数）
    mentioned: int = 0
    rank_sum: int = 0
    top1: int = 0
    top3: int = 0
    top10: int = 0
    sentiment: dict[str, int] = field(default_factory=lambda: dict.fromkeys(SENTIMENTS, 0))

    def __iadd__(self, other: "Counts") -> "Counts":
        for name in ("n", "planned", "mentioned", "rank_sum", "top1", "top3", "top10"):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        for k in SENTIMENTS:
            self.sentiment[k] += other.sentiment[k]
        return self

    @property
    def completion(self) -> float | None:
        return None if self.planned == 0 else min(self.n / self.planned, 1.0)

    @property
    def incomplete(self) -> bool:
        return self.planned > 0 and self.n / self.planned < COMPLETION_OK

    @property
    def avg_rank(self) -> float | None:
        return None if self.mentioned == 0 else round(self.rank_sum / self.mentioned, 2)

    def rate(self, name: str) -> tuple[int, int]:
        """(分子, 分母)：提及率与 Top N 的分母是有效回答，情感的分母是已提及回答（§9.2）。"""
        if name == "mention_rate":
            return self.mentioned, self.n
        if name in ("top1_rate", "top3_rate", "top10_rate"):
            return getattr(self, name.removesuffix("_rate")), self.n
        if name == "negative_rate":
            return self.sentiment["negative"], self.mentioned
        raise KeyError(name)


RATE_NAMES = ("mention_rate", "top1_rate", "top3_rate", "top10_rate", "negative_rate")


def ratio(x: int, n: int) -> float | None:
    return None if n == 0 else round(x / n, 4)


def _base_filter(q, f: Filters):
    q = q.where(AE.brand_id == f.brand_id, AE.run_date.between(f.start, f.end), Question.tier.in_(f.tiers))
    if f.platforms:
        q = q.where(AE.platform_code.in_(f.platforms))
    if f.question_id is not None:
        q = q.where(AE.question_id == f.question_id)
    return q


def aggregate(s: Session, f: Filters, group_by: Sequence[str] = ()) -> dict[tuple, Counts]:
    """按 group_by 分组的计数；key 是分组列取值组成的元组（不分组时 key 为 ()）。"""
    keys = [GROUPABLE[g].label(g) for g in group_by]
    mp = AE.mention_position
    mentioned = mp.is_not(None)
    q = select(
        *keys,
        func.count().label("n"),
        func.count().filter(mentioned).label("mentioned"),
        func.coalesce(func.sum(mp), 0).label("rank_sum"),
        func.count().filter(mp <= 1).label("top1"),
        func.count().filter(mp <= 3).label("top3"),
        func.count().filter(mp <= 10).label("top10"),
        *[func.count().filter(mentioned & (AE.sentiment == k)).label(k) for k in SENTIMENTS],
    ).select_from(answer_effective.join(Question, Question.id == AE.question_id))
    q = _base_filter(q, f)
    if keys:
        q = q.group_by(*keys)
    out: dict[tuple, Counts] = {}
    for row in s.execute(q).mappings():
        key = tuple(row[g] for g in group_by)
        out[key] = Counts(
            n=row["n"], mentioned=row["mentioned"], rank_sum=int(row["rank_sum"]), top1=row["top1"],
            top3=row["top3"], top10=row["top10"], sentiment={k: row[k] for k in SENTIMENTS},
        )  # fmt: skip
    for key, planned in _planned(s, f, group_by).items():
        out.setdefault(key, Counts()).planned = planned
    return out


_PLANNED_GROUP = {"run_date": ProviderTask.run_date, "platform_code": ProviderSubtask.platform_code,
                  "tier": Question.tier, "question_id": ProviderSubtask.question_id}  # fmt: skip


def _planned(s: Session, f: Filters, group_by: Sequence[str]) -> dict[tuple, int]:
    keys = [_PLANNED_GROUP[g].label(g) for g in group_by]
    q = (
        select(*keys, func.count().label("planned"))
        .select_from(ProviderSubtask)
        .join(ProviderTask, ProviderTask.id == ProviderSubtask.provider_task_id)
        .join(Question, Question.id == ProviderSubtask.question_id)
        .where(
            ProviderTask.brand_id == f.brand_id,
            ProviderTask.run_date.between(f.start, f.end),
            Question.tier.in_(f.tiers),
        )
    )
    if f.platforms:
        q = q.where(ProviderSubtask.platform_code.in_(f.platforms))
    if f.question_id is not None:
        q = q.where(ProviderSubtask.question_id == f.question_id)
    if keys:
        q = q.group_by(*keys)
    return {tuple(row[g] for g in group_by): row["planned"] for row in s.execute(q).mappings()}


def total(s: Session, f: Filters) -> Counts:
    return aggregate(s, f).get((), Counts())


def latest_run_date(s: Session, brand_id: int) -> date | None:
    return s.scalar(select(func.max(RawAnswer.run_date)).where(RawAnswer.brand_id == brand_id))


def resolve_window(s: Session, brand_id: int, end: date | None, days: int) -> tuple[date, date, date | None]:
    """(起, 止, 最近有数据的一天)。默认截止到该品牌最近有数据的一天；还没有数据时截止到今天。"""
    latest = latest_run_date(s, brand_id)
    if end is None:
        end = latest or biz_date()
    return end - timedelta(days=days - 1), end, latest


# ---- 数据断层（D-07，§9.4） ---------------------------------------------------------


@dataclass(frozen=True)
class DataBreak:
    """断层两侧的数据不可直接比较。kind：provider_change 换数据源或版本 / llm_fill 开始或停止本地补算 /
    metric_change owner 手工登记的口径变更（对所有客户生效）。before / after 是数据来源，只给内部看。"""

    run_date: date
    kind: str
    before: list[str]
    after: list[str]
    label: str | None = None


def data_breaks(s: Session, brand_id: int, start: date, end: date) -> list[DataBreak]:
    rows = s.execute(
        select(RawAnswer.run_date, RawAnswer.provider, RawAnswer.provider_version,
               RawAnswer.llm_filled.is_not(None).label("filled"))
        .where(RawAnswer.brand_id == brand_id, RawAnswer.run_date.between(start, end))
        .distinct()
    ).all()  # fmt: skip
    by_day: dict[date, set[str]] = {}
    filled: dict[date, bool] = {}
    for d, provider, version, is_filled in rows:
        by_day.setdefault(d, set()).add(f"{provider}/{version or '-'}")
        filled[d] = filled.get(d, False) or is_filled
    out, previous = [], None
    for d in sorted(by_day):
        if previous is not None:
            prev_day, prev_sources = previous
            if by_day[d] != prev_sources:
                out.append(DataBreak(d, "provider_change", sorted(prev_sources), sorted(by_day[d])))
            elif filled[d] != filled[prev_day]:
                label = "开始用本地模型补算判定" if filled[d] else "停止本地模型补算"
                out.append(DataBreak(d, "llm_fill", sorted(prev_sources), sorted(by_day[d]), label))
        previous = (d, by_day[d])
    registered = (settings_store.get(settings_store.METRIC_BREAKS) or {}).get("items", [])
    for item in registered:  # owner 在数据源管理页登记的口径变更（H-12）
        d = date.fromisoformat(item["date"])
        if start <= d <= end:
            out.append(DataBreak(d, "metric_change", [], [], item.get("label")))
    return sorted(out, key=lambda b: b.run_date)


# ---- 显著性（§9.3） -----------------------------------------------------------


@dataclass(frozen=True)
class Change:
    change_pp: float | None
    z: float | None
    significant: bool
    direction: str | None  # up / down / None（波动范围内或样本不足）
    reason: str  # significant / within_noise / insufficient_samples / no_data


def thresholds(workspace_id: int | None = None) -> dict[str, Any]:
    return {**DEFAULT_THRESHOLD, **alerts.threshold("mention_drop", workspace_id)}


def compare(x1: int, n1: int, x2: int, n2: int, th: dict[str, Any]) -> Change:
    """当前窗口 x1/n1 对比上一窗口 x2/n2。"""
    if n1 == 0 or n2 == 0:
        return Change(None, None, False, None, "no_data")
    p1, p2 = x1 / n1, x2 / n2
    change_pp = round((p1 - p2) * 100, 1)
    p = (x1 + x2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    z = 0.0 if se == 0 else round((p1 - p2) / se, 2)
    if n1 < th["min_samples"] or n2 < th["min_samples"]:
        return Change(change_pp, z, False, None, "insufficient_samples")
    if abs(z) >= th["min_z"] and abs(change_pp) >= th["min_change_pp"]:
        return Change(change_pp, z, True, "up" if change_pp > 0 else "down", "significant")
    return Change(change_pp, z, False, None, "within_noise")


def rolling(daily: dict[date, Counts], days: Iterable[date], window: int = 7) -> dict[date, Counts]:
    """每天的滚动窗口计数：当天及之前 window-1 天相加。daily 需要包含窗口起点之前的天。"""
    out: dict[date, Counts] = {}
    for d in days:
        acc = Counts()
        for i in range(window):
            acc += daily.get(d - timedelta(days=i), Counts())
        out[d] = acc
    return out
