"""问题监测（D-04 看板、D-05 问答明细、D-06 趋势、E-14 人工校正），《API 接口规范》§5。

口径全部来自 services/metrics（《技术方案》§9）：判定取 answer_effective，每个比率带分子分母，
环比用 7 日滚动并做显著性判定，完成率 < 90% 标「数据不完整」。一个页面一次请求拿全（I-01）。
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import Date, case, func, select
from sqlalchemy.orm import Session

from app.api.admin.common import (
    TIER_LABELS,
    brand_or_404,
    csv_param,
    platform_names,
    resolve_window,
    tier_param,
)
from app.api.deps import WorkspaceAccess, require
from app.core.errors import NotFound, Unprocessable
from app.core.storage import get_storage
from app.core.timeutil import biz_date
from app.db.models import (
    AnswerBrandRanking,
    AnswerKeywordEval,
    AnswerReference,
    AnswerVideo,
    Correction,
    Question,
    RawAnswer,
)
from app.services import analysis, corrections, metrics, settings_store
from app.services.metrics import AE, Counts, Filters, answer_effective
from app.services.permissions import Perm

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor", tags=["monitoring"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanCorrect = Annotated[WorkspaceAccess, Depends(require(Perm.CORRECT_ANSWER))]
BrandId = Annotated[int, Path(ge=1)]
AnswerId = Annotated[int, Path(ge=1)]
TierName = Literal["core", "important", "longtail", "control"]


# ---- 通用输出结构 ---------------------------------------------------------------


class RateOut(BaseModel):
    value: float | None  # x / n，4 位小数；n = 0 时为 null
    x: int
    n: int


class RateCompare(RateOut):
    previous: RateOut
    change_pp: float | None  # 变化的百分点
    z: float | None
    significant: bool
    direction: Literal["up", "down"] | None
    reason: Literal["significant", "within_noise", "insufficient_samples", "no_data"]


class AvgRankOut(BaseModel):
    value: float | None
    n: int  # 已提及回答数
    previous: float | None
    previous_n: int


class SampleOut(BaseModel):
    valid: int  # 有效回答 n
    planned: int  # 计划 m
    completion: float | None
    incomplete: bool  # 完成率 < 90%：不给结论


class WindowOut(BaseModel):
    start: date
    end: date


class GroupMetrics(BaseModel):
    key: str
    label: str
    sample: SampleOut
    mention_rate: RateOut
    avg_rank: float | None
    top3_rate: RateOut
    negative_rate: RateOut


def rate_out(c: Counts, name: str) -> RateOut:
    x, n = c.rate(name)
    return RateOut(value=metrics.ratio(x, n), x=x, n=n)


def sample_out(c: Counts) -> SampleOut:
    completion = None if c.completion is None else round(c.completion, 4)
    return SampleOut(valid=c.n, planned=c.planned, completion=completion, incomplete=c.incomplete)


def rate_compare(cur: Counts, prev: Counts, name: str, th: dict) -> RateCompare:
    x1, n1 = cur.rate(name)
    x2, n2 = prev.rate(name)
    ch = metrics.compare(x1, n1, x2, n2, th)
    return RateCompare(
        value=metrics.ratio(x1, n1), x=x1, n=n1, previous=RateOut(value=metrics.ratio(x2, n2), x=x2, n=n2),
        change_pp=ch.change_pp, z=ch.z, significant=ch.significant, direction=ch.direction, reason=ch.reason,
    )  # fmt: skip


def group_metrics(key: str, label: str, c: Counts) -> GroupMetrics:
    return GroupMetrics(
        key=key, label=label, sample=sample_out(c), mention_rate=rate_out(c, "mention_rate"), avg_rank=c.avg_rank,
        top3_rate=rate_out(c, "top3_rate"), negative_rate=rate_out(c, "negative_rate"),
    )  # fmt: skip


# ---- D-04 指标看板 -------------------------------------------------------------


class DashboardOut(BaseModel):
    brand_id: int
    latest_run_date: date | None
    window: WindowOut
    previous_window: WindowOut
    sample: SampleOut
    previous_sample: SampleOut
    mention_rate: RateCompare
    top1_rate: RateCompare
    top3_rate: RateCompare
    top10_rate: RateCompare
    negative_rate: RateCompare
    avg_rank: AvgRankOut
    sentiment: dict[str, RateOut]  # 分母是已提及回答
    by_platform: list[GroupMetrics]
    by_tier: list[GroupMetrics]
    control_baseline: GroupMetrics | None  # 对照组单独作为基线，不并入客户指标（§9.1）
    thresholds: dict


@router.get("/dashboard")
def dashboard(
    access: CanView,
    brand_id: BrandId,
    end: date | None = None,
    days: int = Query(default=7, ge=1, le=90),
    tiers: str | None = Query(default=None, description="逗号分隔，默认核心 + 重要 + 长尾（不含对照组）"),
    platforms: str | None = Query(default=None, description="逗号分隔的平台代码"),
) -> DashboardOut:
    s = access.session
    brand_or_404(access, brand_id)
    start, end, latest = resolve_window(s, brand_id, end, days)
    tier_filter = tier_param(tiers)
    f = Filters(brand_id, start, end, tier_filter, csv_param(platforms))
    prev_f = f.shifted(days)
    cur, prev = metrics.total(s, f), metrics.total(s, prev_f)
    th = metrics.thresholds(access.workspace_id)
    names = platform_names(s)
    by_platform = metrics.aggregate(s, f, ["platform_code"])
    by_tier = metrics.aggregate(s, f, ["tier"])
    control = metrics.total(s, Filters(brand_id, start, end, ("control",), f.platforms))
    return DashboardOut(
        brand_id=brand_id, latest_run_date=latest,
        window=WindowOut(start=start, end=end), previous_window=WindowOut(start=prev_f.start, end=prev_f.end),
        sample=sample_out(cur), previous_sample=sample_out(prev),
        **{name: rate_compare(cur, prev, name, th) for name in metrics.RATE_NAMES},
        avg_rank=AvgRankOut(value=cur.avg_rank, n=cur.mentioned, previous=prev.avg_rank, previous_n=prev.mentioned),
        sentiment={k: RateOut(value=metrics.ratio(cur.sentiment[k], cur.mentioned), x=cur.sentiment[k], n=cur.mentioned)
                   for k in metrics.SENTIMENTS},
        by_platform=[group_metrics(p, names.get(p, p), c) for (p,), c in sorted(by_platform.items())],
        by_tier=[group_metrics(t, TIER_LABELS.get(t, t), c) for (t,), c in sorted(by_tier.items())],
        control_baseline=group_metrics("control", "对照组", control) if control.planned or control.n else None,
        thresholds=th,
    )  # fmt: skip


# ---- D-06 趋势 ----------------------------------------------------------------


class TrendPoint(BaseModel):
    run_date: date
    sample: SampleOut
    mention_rate: RateOut
    avg_rank: float | None
    top3_rate: RateOut
    negative_rate: RateOut
    rolling_mention_rate: RateOut  # 7 日滚动：环比默认看它（§9.3）
    rolling_avg_rank: float | None
    rolling_top3_rate: RateOut
    rolling_negative_rate: RateOut


class TrendBreak(BaseModel):
    run_date: date
    kind: Literal["provider_change", "llm_fill", "metric_change"]  # 换数据源或版本 / 开始或停止本地补算 / 口径变更
    before: list[str]
    after: list[str]
    label: str | None = None  # 口径变更时 owner 登记的说明


class TrendsOut(BaseModel):
    brand_id: int
    latest_run_date: date | None
    window: WindowOut
    points: list[TrendPoint]
    breaks: list[TrendBreak]  # 数据断层：换 Provider 或版本的日期，趋势线在此不可直接比较（§9.4）


@router.get("/trends")
def trends(
    access: CanView,
    brand_id: BrandId,
    end: date | None = None,
    days: int = Query(default=30, ge=7, le=180),
    tiers: str | None = None,
    platforms: str | None = None,
) -> TrendsOut:
    """四种指标（提及率 / 平均排名 / Top3 / 负面率）一次返回，前端切换不再请求。"""
    s = access.session
    brand_or_404(access, brand_id)
    start, end, latest = resolve_window(s, brand_id, end, days)
    f = Filters(brand_id, start - timedelta(days=6), end, tier_param(tiers),
                csv_param(platforms))  # fmt: skip
    daily = {k[0]: c for k, c in metrics.aggregate(s, f, ["run_date"]).items()}
    span = [start + timedelta(days=i) for i in range(days)]
    roll = metrics.rolling(daily, span)
    points = []
    for d in span:
        c, r = daily.get(d, Counts()), roll[d]
        points.append(TrendPoint(
            run_date=d, sample=sample_out(c), mention_rate=rate_out(c, "mention_rate"), avg_rank=c.avg_rank,
            top3_rate=rate_out(c, "top3_rate"), negative_rate=rate_out(c, "negative_rate"),
            rolling_mention_rate=rate_out(r, "mention_rate"), rolling_avg_rank=r.avg_rank,
            rolling_top3_rate=rate_out(r, "top3_rate"), rolling_negative_rate=rate_out(r, "negative_rate"),
        ))  # fmt: skip
    return TrendsOut(brand_id=brand_id, latest_run_date=latest, window=WindowOut(start=start, end=end),
                     points=points, breaks=_breaks(s, brand_id, start, end))  # fmt: skip


def _breaks(s: Session, brand_id: int, start: date, end: date) -> list[TrendBreak]:
    """数据断层（D-07，《技术方案》§9.4）：断层两侧的数据不可直接比较。

    - provider_change：当天数据来源（Provider / 版本）组合与前一个有数据的日子不同
    - llm_fill：开始或停止用本地模型补算判定（B-04），判定口径随之改变
    - metric_change：owner 手工登记的口径变更（指标定义、判定逻辑升级），对所有客户生效
    """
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
                out.append(TrendBreak(run_date=d, kind="provider_change", before=sorted(prev_sources),
                                      after=sorted(by_day[d])))  # fmt: skip
            elif filled[d] != filled[prev_day]:
                label = "开始用本地模型补算判定" if filled[d] else "停止本地模型补算"
                out.append(TrendBreak(run_date=d, kind="llm_fill", before=sorted(prev_sources), after=sorted(by_day[d]),
                                      label=label))  # fmt: skip
        previous = (d, by_day[d])
    for item in metric_breaks():
        d = date.fromisoformat(item["date"])
        if start <= d <= end:
            out.append(TrendBreak(run_date=d, kind="metric_change", before=[], after=[], label=item.get("label")))
    return sorted(out, key=lambda b: b.run_date)


def metric_breaks() -> list[dict]:
    """owner 在数据源管理页登记的口径变更（H-12），存 system_setting.metric_breaks。"""
    return list((settings_store.get(settings_store.METRIC_BREAKS) or {}).get("items", []))


# ---- D-05 问答明细 -------------------------------------------------------------


class RefCounts(BaseModel):
    total: int
    cited: int
    own: int
    own_cited: int
    competitor: int
    third: int


class AnswerItem(BaseModel):
    id: int
    run_date: date
    question_id: int
    question: str
    tier: str
    platform_code: str
    platform_name: str
    mode: str
    mention_position: int | None  # 有效值（校正优先）
    sentiment: str | None
    is_corrected: bool
    quadrant: str
    refs: RefCounts
    has_screenshot: bool


class AnswerPage(BaseModel):
    window: WindowOut
    items: list[AnswerItem]
    total: int
    page: int
    page_size: int


@router.get("/answers")
def list_answers(
    access: CanView,
    brand_id: BrandId,
    start: date | None = None,
    end: date | None = None,
    days: int = Query(default=7, ge=1, le=92, description="没给 start 时：截止日往前 days 天"),
    platforms: str | None = None,
    tiers: str | None = None,
    question_id: int | None = Query(default=None, ge=1),
    mentioned: bool | None = None,
    quadrant: Literal["ideal", "cited_no_brand", "found_not_cited", "not_found"] | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> AnswerPage:
    s = access.session
    brand_or_404(access, brand_id)
    if end is None or start is None:
        w_start, w_end, _ = resolve_window(s, brand_id, end, days)
        start, end = start or w_start, end or w_end
    if (end - start).days > 92:
        raise Unprocessable("一次最多查 92 天")
    refs = analysis.ref_stats(start, end)
    quad = analysis.quadrant_case(refs.c.own_cited, refs.c.own, AE.mention_position).label("quadrant")
    q = (
        select(
            AE.id, AE.run_date, AE.question_id, Question.text, Question.tier, AE.platform_code, AE.mode,
            AE.mention_position, AE.sentiment, AE.is_corrected, quad, RawAnswer.screenshot_oss_key,
            *[func.coalesce(refs.c[k], 0).label(f"r_{k}") for k in RefCounts.model_fields],
        )
        .select_from(answer_effective)
        .join(Question, Question.id == AE.question_id)
        .join(RawAnswer, (RawAnswer.id == AE.id) & (RawAnswer.run_date == AE.run_date))
        .outerjoin(refs, (refs.c.answer_id == AE.id) & (refs.c.run_date == AE.run_date))
        .where(AE.brand_id == brand_id, AE.run_date.between(start, end))
    )  # fmt: skip
    if p := csv_param(platforms):
        q = q.where(AE.platform_code.in_(p))
    if t := csv_param(tiers, tuple(TIER_LABELS)):
        q = q.where(Question.tier.in_(t))
    if question_id is not None:
        q = q.where(AE.question_id == question_id)
    if mentioned is not None:
        q = q.where(AE.mention_position.is_not(None) if mentioned else AE.mention_position.is_(None))
    if quadrant is not None:
        q = q.where(quad == quadrant)
    total = s.scalar(select(func.count()).select_from(q.subquery())) or 0
    names = platform_names(s)
    rows = s.execute(q.order_by(AE.run_date.desc(), AE.id.desc()).offset((page - 1) * page_size).limit(page_size))
    items = [
        AnswerItem(
            id=r.id,
            run_date=r.run_date,
            question_id=r.question_id,
            question=r.text,
            tier=r.tier,
            platform_code=r.platform_code,
            platform_name=names.get(r.platform_code, r.platform_code),
            mode=r.mode,
            mention_position=r.mention_position,
            sentiment=r.sentiment,
            is_corrected=bool(r.is_corrected),
            quadrant=r.quadrant,
            refs=RefCounts(**{k: getattr(r, f"r_{k}") for k in RefCounts.model_fields}),
            has_screenshot=bool(r.screenshot_oss_key),
        )  # fmt: skip
        for r in rows
    ]
    return AnswerPage(window=WindowOut(start=start, end=end), items=items, total=total, page=page, page_size=page_size)


class ReferenceOut(BaseModel):
    index: int | None
    title: str | None
    url: str
    domain: str
    site: str | None
    summary: str | None
    is_cited: bool
    owner_type: str | None  # own / competitor / third —— 三色在后端算，前端只渲染
    matched_article_id: int | None
    quadrant: str | None


class RankingOut(BaseModel):
    brand_name: str
    rank: int | None
    is_own: bool
    is_known_competitor: bool


class KeywordEvalOut(BaseModel):
    keyword: str
    nature: str | None
    context: str | None


class VideoOut(BaseModel):
    title: str | None
    url: str | None
    video_platform: str | None
    author: str | None
    position: int | None


class CorrectionOut(BaseModel):
    field: str
    original_value: str | None
    corrected_value: str | None
    note: str | None
    corrected_by: int | None
    created_at: datetime


class EvidenceOut(BaseModel):
    screenshot_url: str | None  # 10 分钟签名 URL（《技术方案》§5），签发前已校验权限
    screenshot_status: Literal["ready", "pending", "none"]
    share_url: str | None
    provider: str
    provider_version: str | None
    completed_at: datetime | None


class AnswerDetail(BaseModel):
    id: int
    run_date: date
    question_id: int
    question: str
    tier: str
    platform_code: str
    platform_name: str
    mode: str
    region_code: str | None
    answer_text: str | None
    reasoning_text: str | None
    mention_position: int | None
    sentiment: str | None
    api_mention_position: int | None  # 供应商原始判定，校正时对照
    api_sentiment: str | None
    is_corrected: bool
    mention_context: str | None
    search_keywords: list[str]
    recommended_questions: list[str]
    quadrant: str
    highlight_own: list[str]  # 原文高亮用：本品牌名与别名
    highlight_competitors: list[str]
    references: list[ReferenceOut]
    rankings: list[RankingOut]
    keyword_evals: list[KeywordEvalOut]
    videos: list[VideoOut]
    corrections: list[CorrectionOut]
    evidence: EvidenceOut


def answer_or_404(s: Session, brand_id: int, answer_id: int) -> RawAnswer:
    ra = s.scalar(select(RawAnswer).where(RawAnswer.id == answer_id, RawAnswer.brand_id == brand_id))
    if ra is None:
        raise NotFound()
    return ra


def effective(s: Session, ra: RawAnswer) -> tuple[int | None, str | None, bool]:
    row = s.execute(
        select(AE.mention_position, AE.sentiment, AE.is_corrected).where(AE.id == ra.id, AE.run_date == ra.run_date)
    ).one()
    return row[0], row[1], bool(row[2])


@router.get("/answers/{answer_id}")
def get_answer(access: CanView, brand_id: BrandId, answer_id: AnswerId) -> AnswerDetail:
    s = access.session
    brand_or_404(access, brand_id)
    ra = answer_or_404(s, brand_id, answer_id)
    position, sentiment, corrected = effective(s, ra)
    question = s.get(Question, ra.question_id)
    child = {"answer_id": ra.id, "run_date": ra.run_date}
    refs = list(s.scalars(select(AnswerReference).filter_by(**child).order_by(AnswerReference.ref_index)))
    mentioned = position is not None
    own_cited = sum(1 for r in refs if r.owner_type == "own" and r.is_cited)
    own = sum(1 for r in refs if r.owner_type == "own")
    quadrant = (
        ("ideal" if mentioned else "cited_no_brand") if own_cited else ("found_not_cited" if own else "not_found")
    )
    own_terms, comp_terms = analysis.brand_terms(s, brand_id)
    key = ra.screenshot_oss_key
    status = "pending" if key is None else ("none" if key == "" else "ready")
    return AnswerDetail(
        id=ra.id, run_date=ra.run_date, question_id=ra.question_id, question=question.text if question else "",
        tier=question.tier if question else "", platform_code=ra.platform_code,
        platform_name=platform_names(s).get(ra.platform_code, ra.platform_code), mode=ra.mode,
        region_code=ra.region_code, answer_text=ra.answer_text, reasoning_text=ra.reasoning_text,
        mention_position=position, sentiment=sentiment, api_mention_position=ra.mention_position,
        api_sentiment=ra.sentiment, is_corrected=corrected, mention_context=ra.mention_context,
        search_keywords=list(ra.search_keywords or []), recommended_questions=list(ra.recommended_questions or []),
        quadrant=quadrant, highlight_own=own_terms, highlight_competitors=comp_terms,
        references=[
            ReferenceOut(
                index=r.ref_index, title=r.title, url=r.url, domain=r.domain, site=r.site, summary=r.summary,
                is_cited=r.is_cited, owner_type=r.owner_type, matched_article_id=r.matched_article_id,
                quadrant=analysis.reference_quadrant(r.owner_type, r.is_cited, mentioned),
            )
            for r in refs
        ],
        rankings=[
            RankingOut(brand_name=b.brand_name, rank=b.rank, is_own=b.is_own, is_known_competitor=b.is_known_competitor)
            for b in s.scalars(select(AnswerBrandRanking).filter_by(**child).order_by(AnswerBrandRanking.rank))
        ],
        keyword_evals=[
            KeywordEvalOut(keyword=k.keyword, nature=k.nature, context=k.context)
            for k in s.scalars(select(AnswerKeywordEval).filter_by(**child))
        ],
        videos=[
            VideoOut(title=v.title, url=v.url, video_platform=v.video_platform, author=v.author, position=v.position)
            for v in s.scalars(select(AnswerVideo).filter_by(**child).order_by(AnswerVideo.position))
        ],
        corrections=[
            CorrectionOut(field=c.field, original_value=c.original_value, corrected_value=c.corrected_value,
                          note=c.note, corrected_by=c.corrected_by, created_at=c.created_at)
            for c in s.scalars(select(Correction).filter_by(**child).order_by(Correction.created_at.desc()))
        ],
        evidence=EvidenceOut(
            screenshot_url=get_storage().signed_url(key) if status == "ready" else None, screenshot_status=status,
            share_url=ra.share_url, provider=ra.provider, provider_version=ra.provider_version,
            completed_at=ra.completed_at,
        ),
    )  # fmt: skip


# ---- E-14 人工校正 -------------------------------------------------------------


class CorrectionIn(BaseModel):
    field: Literal["mention_position", "sentiment"]
    value: int | str | None = Field(
        description="mention_position：1–100 或 null（改判未提及）；sentiment：三选一或 null"
    )
    note: str | None = Field(default=None, max_length=500)


class CorrectionResult(BaseModel):
    answer_id: int
    mention_position: int | None
    sentiment: str | None
    is_corrected: bool


def _normalize_value(field: str, value: int | str | None) -> str | None:
    if value is None:
        return None
    if field == "mention_position":
        try:
            pos = int(value)
        except (TypeError, ValueError) as exc:
            raise Unprocessable("提及位置必须是 1–100 的整数，或 null 表示未提及") from exc
        if not 1 <= pos <= 100:
            raise Unprocessable("提及位置必须是 1–100 的整数，或 null 表示未提及")
        return str(pos)
    if value not in metrics.SENTIMENTS:
        raise Unprocessable("情感只能是 positive / neutral / negative，或 null")
    return str(value)


@router.post("/answers/{answer_id}/correct")
def correct_answer(body: CorrectionIn, access: CanCorrect, brand_id: BrandId, answer_id: AnswerId) -> CorrectionResult:
    """校正值经 answer_effective 立即回流全部指标。提交与原判定相同的值 = 确认无误，计入准确率。"""
    s = access.session
    brand_or_404(access, brand_id)
    ra = answer_or_404(s, brand_id, answer_id)
    original = getattr(ra, body.field)
    s.add(Correction(
        workspace_id=access.workspace_id, run_date=ra.run_date, answer_id=ra.id, field=body.field,
        original_value=None if original is None else str(original),
        corrected_value=_normalize_value(body.field, body.value), corrected_by=access.user.id, note=body.note,
    ))  # fmt: skip
    s.flush()
    position, sentiment, corrected = effective(s, ra)
    return CorrectionResult(answer_id=ra.id, mention_position=position, sentiment=sentiment, is_corrected=corrected)


class QueueItem(BaseModel):
    id: int
    run_date: date
    question: str
    platform_code: str
    platform_name: str
    answer_text: str | None
    mention_context: str | None
    mention_position: int | None  # 供应商判定（或本地模型补算，见 llm_filled）
    sentiment: str | None
    llm_filled: list[str] | None


class QueueOut(BaseModel):
    items: list[QueueItem]
    highlight_own: list[str]
    highlight_competitors: list[str]
    unreviewed_total: int


@router.get("/corrections/queue")
def correction_queue(
    access: CanCorrect,
    brand_id: BrandId,
    days: int = Query(default=7, ge=1, le=90),
    size: int = Query(default=20, ge=1, le=100),
    platforms: str | None = None,
) -> QueueOut:
    """随机抽检：从近 N 天还没人看过的回答里随机抽 size 条（每周质量抽检 SOP 用）。"""
    s = access.session
    brand_or_404(access, brand_id)
    q = corrections.unreviewed(biz_date(), days, brand_id=brand_id, platforms=csv_param(platforms))
    unreviewed, sampled = corrections.sample(s, q, size)
    names = platform_names(s)
    own_terms, comp_terms = analysis.brand_terms(s, brand_id)
    items = [
        QueueItem(
            id=ra.id,
            run_date=ra.run_date,
            question=text,
            platform_code=ra.platform_code,
            platform_name=names.get(ra.platform_code, ra.platform_code),
            answer_text=ra.answer_text,
            mention_context=ra.mention_context,
            mention_position=ra.mention_position,
            sentiment=ra.sentiment,
            llm_filled=ra.llm_filled,
        )  # fmt: skip
        for ra, text in sampled
    ]
    return QueueOut(items=items, highlight_own=own_terms, highlight_competitors=comp_terms, unreviewed_total=unreviewed)


class AccuracyRow(BaseModel):
    platform_code: str
    platform_name: str
    field: str
    reviewed: int  # 人工看过的回答数（同一回答同一字段只算最新一次）
    changed: int  # 其中改判的
    accuracy: float | None


def _latest_corrections(since: date):
    """每条回答每个字段只取最新一次校正：同一判定改了又改，准确率只按最后的结论算。"""
    return (
        select(
            Correction.answer_id, Correction.run_date, Correction.field, Correction.original_value,
            Correction.corrected_value,
            func.row_number().over(
                partition_by=(Correction.answer_id, Correction.run_date, Correction.field),
                order_by=(Correction.created_at.desc(), Correction.id.desc()),
            ).label("rn"),
        )
        .where(Correction.run_date >= since)
        .subquery()
    )  # fmt: skip


@router.get("/corrections/accuracy")
def correction_accuracy(
    access: CanView, brand_id: BrandId, days: int = Query(default=30, ge=1, le=365)
) -> list[AccuracyRow]:
    """供应商判定准确率 = 1 − 改判数 / 抽检数，按平台 × 字段。正式接客户前要求提及判定 > 90%（§J）。"""
    s = access.session
    brand_or_404(access, brand_id)
    latest = _latest_corrections(biz_date() - timedelta(days=days - 1))
    changed = latest.c.original_value.is_distinct_from(latest.c.corrected_value)
    rows = s.execute(
        select(RawAnswer.platform_code, latest.c.field, func.count(), func.count().filter(changed))
        .join(RawAnswer, (RawAnswer.id == latest.c.answer_id) & (RawAnswer.run_date == latest.c.run_date))
        .where(latest.c.rn == 1, RawAnswer.brand_id == brand_id)
        .group_by(RawAnswer.platform_code, latest.c.field)
        .order_by(RawAnswer.platform_code, latest.c.field)
    ).all()
    names = platform_names(s)
    return [
        AccuracyRow(
            platform_code=p,
            platform_name=names.get(p, p),
            field=fld,
            reviewed=n,
            changed=c,
            accuracy=metrics.ratio(n - c, n),
        )  # fmt: skip
        for p, fld, n, c in rows
    ]


class AccuracyCell(BaseModel):
    week: date  # 周一（按回答的检测日期分周）
    reviewed: int
    changed: int
    accuracy: float | None


class AccuracyTrendRow(BaseModel):
    platform_code: str
    platform_name: str
    judge: Literal["provider", "llm"]  # 被校正的是供应商判定，还是本地模型补算的判定（B-04）
    weeks: list[AccuracyCell]


class AccuracyTrendOut(BaseModel):
    field: str
    weeks: list[date]
    rows: list[AccuracyTrendRow]


@router.get("/corrections/accuracy-trend")
def correction_accuracy_trend(
    access: CanView,
    brand_id: BrandId,
    weeks: int = Query(default=12, ge=2, le=52),
    field: Literal["mention_position", "sentiment"] = "mention_position",
    end: date | None = None,
) -> AccuracyTrendOut:
    """E-15 准确率趋势：按平台 × 周（按回答的检测日期分周），供应商判定与本地补算分开。

    默认截止到该品牌最近有数据的一天。某平台持续偏低就调整权重或加一层本地复核。
    """
    s = access.session
    brand_or_404(access, brand_id)
    last = end or metrics.latest_run_date(s, brand_id) or biz_date()
    first = last - timedelta(days=last.weekday() + 7 * (weeks - 1))
    latest = _latest_corrections(first)
    changed = latest.c.original_value.is_distinct_from(latest.c.corrected_value)
    week = func.date_trunc("week", latest.c.run_date).cast(Date).label("week")
    judge = case((RawAnswer.llm_filled.any(latest.c.field), "llm"), else_="provider").label("judge")
    rows = s.execute(
        select(RawAnswer.platform_code, judge, week, func.count(), func.count().filter(changed))
        .join(RawAnswer, (RawAnswer.id == latest.c.answer_id) & (RawAnswer.run_date == latest.c.run_date))
        .where(latest.c.rn == 1, latest.c.field == field, RawAnswer.brand_id == brand_id)
        .group_by(RawAnswer.platform_code, judge, week)
    ).all()
    names = platform_names(s)
    all_weeks = [first + timedelta(days=7 * i) for i in range(weeks)]
    cells: dict[tuple[str, str], dict[date, tuple[int, int]]] = defaultdict(dict)
    for p, j, wk, n, c in rows:
        cells[(p, j)][wk] = (n, c)
    return AccuracyTrendOut(
        field=field, weeks=all_weeks,
        rows=[
            AccuracyTrendRow(
                platform_code=p, platform_name=names.get(p, p), judge=j,
                weeks=[
                    AccuracyCell(week=wk, reviewed=n, changed=c, accuracy=metrics.ratio(n - c, n))
                    for wk in all_weeks
                    for n, c in [by_week.get(wk, (0, 0))]
                ],
            )
            for (p, j), by_week in sorted(cells.items())
        ],
    )  # fmt: skip
