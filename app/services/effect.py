"""效果归因（《技术方案》§10）：收录滞后期按平台汇总（E-12）、Before/After + 对照组基线扣除（E-13）。

- 滞后期四时点：发文 → 首次被搜到（进信源列表）→ 首次被引用 → 首次带来提及
- Before/After：发文前 7 天 vs 发文后 14 天（发文当天不计入）。对照组同期的变化即大盘波动，
  净效果 = 目标变化 − 对照组变化
- 置信度如实标注：观察期未满、样本不足、对照组没数据、同期还有别的文章，都会降级并写明理由，
  不给客户虚假精确
"""

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.timeutil import BIZ_TZ
from app.db.models import Article, ArticleUrl, RawAnswer
from app.services import analysis, metrics
from app.services.metrics import Counts, Filters

BEFORE_DAYS = 7
AFTER_DAYS = 14
MILESTONES = ("referenced", "cited", "mention")


def published_day(au: ArticleUrl) -> date | None:
    return au.published_at.astimezone(BIZ_TZ).date() if au.published_at else None


# ---- E-12 收录滞后期按平台 ---------------------------------------------------------


@dataclass
class LagSummary:
    median: float | None
    n: int  # 已到达该时点的文章数
    pending: int  # 已发布但在该平台还没到达该时点的文章数
    min: int | None = None
    max: int | None = None


@dataclass
class PlatformLag:
    platform_code: str
    milestones: dict[str, LagSummary] = field(default_factory=dict)


def _summary(lags: list[int], total: int) -> LagSummary:
    if not lags:
        return LagSummary(median=None, n=0, pending=total)
    return LagSummary(median=float(statistics.median(lags)), n=len(lags), pending=total - len(lags), min=min(lags),
                      max=max(lags))  # fmt: skip


def lag_stats(s: Session, brand_id: int, tracked: list[ArticleUrl]) -> tuple[list[PlatformLag], PlatformLag, int]:
    """返回 (按平台, 不分平台, 参与统计的文章数)。只统计填了发布时间的文章。"""
    published = {au.id: published_day(au) for au in tracked if au.published_at}
    if not published:
        return [], PlatformLag("all", {m: _summary([], 0) for m in MILESTONES}), 0
    rows = analysis.article_reference_rows(s, brand_id, None, None, metrics.CUSTOMER_TIERS)
    first: dict[tuple[int, str], dict[str, date]] = defaultdict(dict)
    for r in rows:
        if r.article_url_id not in published:
            continue
        hits = {"referenced": True, "cited": r.is_cited, "mention": r.is_cited and r.mentioned}
        for scope in (r.platform_code, "all"):
            slot = first[(r.article_url_id, scope)]
            for m, ok in hits.items():
                if ok and (m not in slot or r.run_date < slot[m]):
                    slot[m] = r.run_date
    since = min(published.values())
    platforms = sorted(
        set(
            s.scalars(
                select(RawAnswer.platform_code)
                .where(RawAnswer.brand_id == brand_id, RawAnswer.run_date >= since)
                .distinct()
            )
        )  # fmt: skip
        | {p for _, p in first if p != "all"}
    )
    total = len(published)

    def collect(scope: str) -> PlatformLag:
        lags: dict[str, list[int]] = {m: [] for m in MILESTONES}
        for aid, pub in published.items():
            slot = first.get((aid, scope), {})
            for m in MILESTONES:
                if m in slot:
                    lags[m].append((slot[m] - pub).days)
        return PlatformLag(scope, {m: _summary(lags[m], total) for m in MILESTONES})

    return [collect(p) for p in platforms], collect("all"), total


# ---- E-13 Before / After ---------------------------------------------------------


@dataclass
class Window:
    start: date
    end: date
    counts: Counts


@dataclass
class BeforeAfter:
    published: date
    scope: str  # target_question / all_questions
    before: Window
    after: Window
    observed_days: int  # 发文后已过去、有数据的天数（满 14 天才算观察期结束）
    change: metrics.Change
    control_before: Counts
    control_after: Counts
    control_change_pp: float | None
    net_change_pp: float | None
    confidence: str  # high / medium / low
    reasons: list[str]
    concurrent: list[ArticleUrl]
    article_cited_after: int


def _pp(c1: Counts, c2: Counts) -> float | None:
    x1, n1 = c1.rate("mention_rate")
    x2, n2 = c2.rate("mention_rate")
    if not n1 or not n2:
        return None
    return round((x1 / n1 - x2 / n2) * 100, 1)


def before_after(s: Session, brand_id: int, au: ArticleUrl, today: date) -> BeforeAfter | None:
    pub = published_day(au)
    if pub is None:
        return None
    article = s.get(Article, au.article_id) if au.article_id else None
    target = article.target_question_id if article else None
    b_start, b_end = pub - timedelta(days=BEFORE_DAYS), pub - timedelta(days=1)
    a_start, a_end = pub + timedelta(days=1), pub + timedelta(days=AFTER_DAYS)
    latest = metrics.latest_run_date(s, brand_id)
    observed_end = min(a_end, latest) if latest else a_start - timedelta(days=1)
    observed = max((observed_end - a_start).days + 1, 0)

    def counts(start: date, end: date, tiers=metrics.CUSTOMER_TIERS, question_id=target) -> Counts:
        if end < start:
            return Counts()
        return metrics.total(s, Filters(brand_id, start, end, tiers, question_id=question_id))

    before, after = counts(b_start, b_end), counts(a_start, observed_end)
    th = metrics.thresholds(au.workspace_id)
    x1, n1 = after.rate("mention_rate")
    x2, n2 = before.rate("mention_rate")
    change = metrics.compare(x1, n1, x2, n2, th)
    ctl_before = counts(b_start, b_end, ("control",), None)
    ctl_after = counts(a_start, observed_end, ("control",), None)
    ctl_pp = _pp(ctl_after, ctl_before)
    net = None if change.change_pp is None or ctl_pp is None else round(change.change_pp - ctl_pp, 1)

    concurrent = _concurrent(s, brand_id, au, target, b_start, a_end)
    cited_after = sum(
        1
        for r in {(r.answer_id, r.run_date): r for r in analysis.article_reference_rows(
            s, brand_id, a_start, observed_end, metrics.CUSTOMER_TIERS, article_url_id=au.id)}.values()
        if r.is_cited
    ) if observed else 0  # fmt: skip

    reasons: list[str] = []
    low = medium = False
    if observed < AFTER_DAYS:
        low = True
        reasons.append(f"观察期未满：发文后 {AFTER_DAYS} 天里只过了 {observed} 天")
    if change.reason in ("insufficient_samples", "no_data"):
        low = True
        reasons.append(f"样本不足：发文前 {n2} 条、发文后 {n1} 条有效回答，两边都要 ≥ {th['min_samples']}")
    if concurrent:
        low = True
        reasons.append(f"同期还发布了 {len(concurrent)} 篇相关文章，效果无法单独归因到这一篇")
    if ctl_pp is None:
        medium = True
        reasons.append("对照组同期没有数据，无法扣除大盘波动")
    if change.reason == "within_noise":
        medium = True
        reasons.append("提及率变化在波动范围内（未通过显著性判定）")
    if not reasons:
        reasons.append("观察期已满、样本充足、对照组已扣除、同期无其他文章")
    confidence = "low" if low else "medium" if medium else "high"
    return BeforeAfter(
        published=pub, scope="target_question" if target else "all_questions",
        before=Window(b_start, b_end, before), after=Window(a_start, a_end, after), observed_days=observed,
        change=change, control_before=ctl_before, control_after=ctl_after, control_change_pp=ctl_pp,
        net_change_pp=net, confidence=confidence, reasons=reasons, concurrent=concurrent,
        article_cited_after=cited_after,
    )  # fmt: skip


def _concurrent(
    s: Session, brand_id: int, au: ArticleUrl, target: int | None, start: date, end: date
) -> list[ArticleUrl]:
    """同一观察窗口里发布的其他文章：目标问题相同，或任意一方没设目标问题（影响范围重叠）。"""
    q = (
        select(ArticleUrl)
        .outerjoin(Article, Article.id == ArticleUrl.article_id)
        .where(ArticleUrl.brand_id == brand_id, ArticleUrl.id != au.id, ArticleUrl.published_at.is_not(None))
    )
    if target is not None:
        q = q.where(or_(Article.target_question_id == target, Article.target_question_id.is_(None),
                        ArticleUrl.article_id.is_(None)))  # fmt: skip
    return [a for a in s.scalars(q) if start <= published_day(a) <= end]


# ---- F-16 文章库按效果排序 ---------------------------------------------------------


@dataclass
class ArticleEffect:
    urls: int  # 一篇排到多个账号时有多个链接，被引次数相加
    published: date | None  # 最早发布的那条
    referenced: int  # 近 N 天被搜到（进信源列表）的回答数
    cited: int  # 近 N 天被引用的回答数
    cited_with_mention: int
    days_to_cited: int | None  # 发文 → 首次被引用，多个链接取最短
    net_change_pp: float | None  # 带来的提及变化（发文前后、扣除对照组，E-13），取最早发布的链接
    confidence: str | None
    quadrant: str  # 近 N 天到过的最好象限

    def sort_key(self) -> tuple:
        """被引次数多的在前 → 提及净变化大的在前 → 滞后期短的在前；没数据的排后面。"""
        return (
            -self.cited,
            -(self.net_change_pp if self.net_change_pp is not None else float("-inf")),
            self.days_to_cited if self.days_to_cited is not None else 10**6,
        )


def article_effects(
    s: Session, brand_id: int, article_ids: list[int], days: int, today: date
) -> dict[int, ArticleEffect]:
    urls: dict[int, list[ArticleUrl]] = defaultdict(list)
    for au in s.scalars(
        select(ArticleUrl).where(ArticleUrl.brand_id == brand_id, ArticleUrl.article_id.in_(article_ids))
    ):
        urls[au.article_id].append(au)
    if not urls:
        return {}
    end = metrics.latest_run_date(s, brand_id) or today
    start = end - timedelta(days=days - 1)
    window: dict[int, dict] = defaultdict(dict)
    for r in analysis.article_reference_rows(s, brand_id, start, end, metrics.CUSTOMER_TIERS):
        window[r.article_url_id][(r.answer_id, r.run_date)] = r  # 同一回答引用同一链接多次只算一次
    first_cited: dict[int, date] = {}
    for r in analysis.article_reference_rows(s, brand_id, None, None, metrics.CUSTOMER_TIERS):
        if r.is_cited and (r.article_url_id not in first_cited or r.run_date < first_cited[r.article_url_id]):
            first_cited[r.article_url_id] = r.run_date

    out = {}
    for article_id, aus in urls.items():
        rows = [r for au in aus for r in window.get(au.id, {}).values()]
        cited = [r for r in rows if r.is_cited]
        lags = [(first_cited[au.id] - pub).days for au in aus
                if au.id in first_cited and (pub := published_day(au)) is not None]  # fmt: skip
        if any(r.mentioned for r in cited):
            quadrant = "ideal"
        elif cited:
            quadrant = "cited_no_brand"
        else:
            quadrant = "found_not_cited" if rows else "not_found"
        earliest = min(aus, key=lambda au: (au.published_at is None, au.published_at))
        ba = before_after(s, brand_id, earliest, today)
        out[article_id] = ArticleEffect(
            urls=len(aus), published=published_day(earliest), referenced=len(rows), cited=len(cited),
            cited_with_mention=sum(1 for r in cited if r.mentioned), days_to_cited=min(lags) if lags else None,
            net_change_pp=ba.net_change_pp if ba else None, confidence=ba.confidence if ba else None,
            quadrant=quadrant,
        )  # fmt: skip
    return out
