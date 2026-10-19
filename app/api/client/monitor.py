"""客户只读端（G-03 / G-04，《API 接口规范》§9）：独立实现，不 import 管理端的任何接口或返回模型。

零泄露靠「只写客户该看的字段」：成本、单价、配额、数据来源、模型、检索词、未发布内容、内部 id 一个都不定义，
而不是复用管理端再删字段（新增字段时极易漏删）。tests/security/test_client_zero_leak.py 对字段名做禁用词扫描、
用金丝雀字符串遍历全部客户端接口。指标口径与管理端同源（services/metrics：校正值优先、比率带 x/n、显著性）。
"""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import ClientAccess, ClientDep
from app.core.errors import NotFound
from app.core.storage import get_storage
from app.db.models import AnswerBrandRanking, AnswerReference, ArticleUrl, Brand, PlatformDict, Question, RawAnswer
from app.services import analysis, competition, delivery, metrics
from app.services.metrics import AE, Counts, Filters, answer_effective

router = APIRouter(prefix="/api/client", tags=["client"])
BrandQuery = Annotated[int, Query(ge=1, description="本客户的品牌 id")]
Quadrant = Literal["ideal", "cited_no_brand", "found_not_cited", "not_found"]
BREAK_LABEL = "数据口径调整：这一天前后的数值不宜直接比较"


def _brand(access: ClientAccess, brand_id: int) -> Brand:
    """作用域会话受 RLS 约束：别的客户的品牌读不到，统一 404。"""
    brand = access.session.get(Brand, brand_id)
    if brand is None or brand.deleted_at is not None or not brand.is_active:
        raise NotFound()
    return brand


def _platform_names(s: Session) -> dict[str, str]:
    return dict(s.execute(select(PlatformDict.code, PlatformDict.name)).all())


# ---- 账号 ---------------------------------------------------------------------------------


class ClientBrandOut(BaseModel):
    id: int
    name: str


class ClientDeliveryOut(BaseModel):
    """白标（G-07）：页头、浏览器标题、图表导出的页脚都用它；没设置时是中性名称。"""

    name: str
    has_logo: bool  # 图片经 GET /api/client/logo 读取


class ClientMeOut(BaseModel):
    email: str
    display_name: str
    customer_name: str
    brands: list[ClientBrandOut]
    delivery: ClientDeliveryOut


@router.get("/me")
def me(access: ClientDep) -> ClientMeOut:
    brands = access.session.scalars(
        select(Brand).where(Brand.deleted_at.is_(None), Brand.is_active).order_by(Brand.id)
    ).all()
    d = delivery.resolve(access.workspace_id)
    return ClientMeOut(
        email=access.user.email, display_name=access.user.display_name, customer_name=access.workspace_name,
        brands=[ClientBrandOut(id=b.id, name=b.name) for b in brands],
        delivery=ClientDeliveryOut(name=d.name, has_logo=bool(d.logo_key)),
    )  # fmt: skip


@router.get("/logo", response_class=Response)
def logo(access: ClientDep) -> Response:
    """交付品牌的 logo（客户覆盖优先，其次全局）。没有 logo 时 404。"""
    d = delivery.resolve(access.workspace_id)
    if d.logo_key is None:
        raise NotFound()
    data, content_type = delivery.read_logo(d.logo_key)
    return Response(data, media_type=content_type, headers={"Cache-Control": "private, no-store"})


# ---- 指标 ---------------------------------------------------------------------------------


class ClientRate(BaseModel):
    value: float | None  # x / n；n = 0 时为 null
    x: int
    n: int


class ClientRateChange(ClientRate):
    previous: ClientRate
    change_pp: float | None  # 变化的百分点
    significant: bool  # 两个窗口样本都够、且变化超出正常波动才算
    direction: Literal["up", "down"] | None
    reason: Literal["significant", "within_noise", "insufficient_samples", "no_data"]


class ClientRank(BaseModel):
    value: float | None
    n: int  # 已提及的回答数
    previous: float | None


class ClientWindow(BaseModel):
    start: date
    end: date


class ClientPlatformRow(BaseModel):
    platform_code: str
    platform_name: str
    answers: int
    incomplete: bool
    mention_rate: ClientRate
    avg_rank: float | None
    top3_rate: ClientRate
    negative_rate: ClientRate


def _rate(c: Counts, name: str) -> ClientRate:
    x, n = c.rate(name)
    return ClientRate(value=metrics.ratio(x, n), x=x, n=n)


def _change(cur: Counts, prev: Counts, name: str, th: dict) -> ClientRateChange:
    x1, n1 = cur.rate(name)
    x2, n2 = prev.rate(name)
    ch = metrics.compare(x1, n1, x2, n2, th)
    return ClientRateChange(
        value=metrics.ratio(x1, n1), x=x1, n=n1, previous=ClientRate(value=metrics.ratio(x2, n2), x=x2, n=n2),
        change_pp=ch.change_pp, significant=ch.significant, direction=ch.direction, reason=ch.reason,
    )  # fmt: skip


def _platform_row(code: str, name: str, c: Counts) -> ClientPlatformRow:
    return ClientPlatformRow(
        platform_code=code, platform_name=name, answers=c.n, incomplete=c.incomplete,
        mention_rate=_rate(c, "mention_rate"), avg_rank=c.avg_rank, top3_rate=_rate(c, "top3_rate"),
        negative_rate=_rate(c, "negative_rate"),
    )  # fmt: skip


class ClientDashboardOut(BaseModel):
    brand: ClientBrandOut
    latest_run_date: date | None
    window: ClientWindow
    previous_window: ClientWindow
    answers: int  # 有效回答数
    incomplete: bool  # 这一期有平台没跑完，结论仅供参考
    mention_rate: ClientRateChange
    top1_rate: ClientRateChange
    top3_rate: ClientRateChange
    top10_rate: ClientRateChange
    negative_rate: ClientRateChange
    avg_rank: ClientRank
    sentiment: dict[str, ClientRate]  # 分母是已提及的回答
    by_platform: list[ClientPlatformRow]
    control_baseline: ClientPlatformRow | None  # 对照组：同期不做优化的问题，扣掉大盘波动用


@router.get("/monitor/dashboard")
def dashboard(access: ClientDep, brand_id: BrandQuery, days: int = Query(default=7, ge=1, le=90)) -> ClientDashboardOut:
    s = access.session
    brand = _brand(access, brand_id)
    start, end, latest = metrics.resolve_window(s, brand_id, None, days)
    f = Filters(brand_id, start, end)
    prev_f = f.shifted(days)
    cur, prev = metrics.total(s, f), metrics.total(s, prev_f)
    th = metrics.thresholds(access.workspace_id)
    names = _platform_names(s)
    control = metrics.total(s, Filters(brand_id, start, end, ("control",)))
    return ClientDashboardOut(
        brand=ClientBrandOut(id=brand.id, name=brand.name), latest_run_date=latest,
        window=ClientWindow(start=start, end=end), previous_window=ClientWindow(start=prev_f.start, end=prev_f.end),
        answers=cur.n, incomplete=cur.incomplete,
        **{name: _change(cur, prev, name, th) for name in metrics.RATE_NAMES},
        avg_rank=ClientRank(value=cur.avg_rank, n=cur.mentioned, previous=prev.avg_rank),
        sentiment={k: ClientRate(value=metrics.ratio(cur.sentiment[k], cur.mentioned), x=cur.sentiment[k],
                                 n=cur.mentioned) for k in metrics.SENTIMENTS},
        by_platform=[_platform_row(p, names.get(p, p), c)
                     for (p,), c in sorted(metrics.aggregate(s, f, ["platform_code"]).items())],
        control_baseline=_platform_row("control", "对照组", control) if control.n else None,
    )  # fmt: skip


class ClientTrendPoint(BaseModel):
    run_date: date
    answers: int
    mention_rate: ClientRate
    avg_rank: float | None
    top3_rate: ClientRate
    negative_rate: ClientRate
    rolling_mention_rate: ClientRate  # 7 日滚动：单日样本小、波动大，看趋势以它为准
    rolling_avg_rank: float | None
    rolling_top3_rate: ClientRate
    rolling_negative_rate: ClientRate


class ClientTrendBreak(BaseModel):
    run_date: date
    label: str  # 只说「口径调整」，不说换了什么数据来源


class ClientTrendsOut(BaseModel):
    brand: ClientBrandOut
    window: ClientWindow
    points: list[ClientTrendPoint]
    breaks: list[ClientTrendBreak]


def _trend_points(s: Session, brand_id: int, start: date, end: date) -> list[ClientTrendPoint]:
    days = (end - start).days + 1
    daily = {k[0]: c for k, c in metrics.aggregate(s, Filters(brand_id, start - timedelta(days=6), end),
                                                   ["run_date"]).items()}  # fmt: skip
    span = [start + timedelta(days=i) for i in range(days)]
    roll = metrics.rolling(daily, span)
    out = []
    for d in span:
        c, r = daily.get(d, Counts()), roll[d]
        out.append(ClientTrendPoint(
            run_date=d, answers=c.n, mention_rate=_rate(c, "mention_rate"), avg_rank=c.avg_rank,
            top3_rate=_rate(c, "top3_rate"), negative_rate=_rate(c, "negative_rate"),
            rolling_mention_rate=_rate(r, "mention_rate"), rolling_avg_rank=r.avg_rank,
            rolling_top3_rate=_rate(r, "top3_rate"), rolling_negative_rate=_rate(r, "negative_rate"),
        ))  # fmt: skip
    return out


def _client_breaks(s: Session, brand_id: int, start: date, end: date) -> list[ClientTrendBreak]:
    days = sorted({b.run_date for b in metrics.data_breaks(s, brand_id, start, end)})
    return [ClientTrendBreak(run_date=d, label=BREAK_LABEL) for d in days]


@router.get("/monitor/trends")
def trends(access: ClientDep, brand_id: BrandQuery, days: int = Query(default=30, ge=7, le=180)) -> ClientTrendsOut:
    s = access.session
    brand = _brand(access, brand_id)
    start, end, _ = metrics.resolve_window(s, brand_id, None, days)
    return ClientTrendsOut(
        brand=ClientBrandOut(id=brand.id, name=brand.name), window=ClientWindow(start=start, end=end),
        points=_trend_points(s, brand_id, start, end), breaks=_client_breaks(s, brand_id, start, end),
    )  # fmt: skip


class ClientOverviewOut(BaseModel):
    brand: ClientBrandOut
    latest_run_date: date | None
    window: ClientWindow
    answers: int
    platforms: int  # 有数据的 AI 平台数
    questions: int  # 有数据的问题数
    mention_rate: ClientRateChange
    top3_rate: ClientRateChange
    negative_rate: ClientRateChange
    avg_rank: ClientRank
    sentiment: dict[str, ClientRate]
    trend: list[ClientTrendPoint]  # 近 30 天
    breaks: list[ClientTrendBreak]


@router.get("/overview")
def overview(access: ClientDep, brand_id: BrandQuery) -> ClientOverviewOut:
    """首页一次拿全（I-01）：近 7 天对比前 7 天 + 近 30 天趋势。"""
    s = access.session
    brand = _brand(access, brand_id)
    start, end, latest = metrics.resolve_window(s, brand_id, None, 7)
    f = Filters(brand_id, start, end)
    cur, prev = metrics.total(s, f), metrics.total(s, f.shifted(7))
    th = metrics.thresholds(access.workspace_id)
    platforms = sum(1 for c in metrics.aggregate(s, f, ["platform_code"]).values() if c.n)  # 不含对照组
    questions = sum(1 for c in metrics.aggregate(s, f, ["question_id"]).values() if c.n)
    trend_start = end - timedelta(days=29)
    return ClientOverviewOut(
        brand=ClientBrandOut(id=brand.id, name=brand.name), latest_run_date=latest,
        window=ClientWindow(start=start, end=end), answers=cur.n, platforms=platforms, questions=questions,
        mention_rate=_change(cur, prev, "mention_rate", th), top3_rate=_change(cur, prev, "top3_rate", th),
        negative_rate=_change(cur, prev, "negative_rate", th),
        avg_rank=ClientRank(value=cur.avg_rank, n=cur.mentioned, previous=prev.avg_rank),
        sentiment={k: ClientRate(value=metrics.ratio(cur.sentiment[k], cur.mentioned), x=cur.sentiment[k],
                                 n=cur.mentioned) for k in metrics.SENTIMENTS},
        trend=_trend_points(s, brand_id, trend_start, end), breaks=_client_breaks(s, brand_id, trend_start, end),
    )  # fmt: skip


# ---- 问答明细与证据链 ---------------------------------------------------------------------


class ClientAnswerItem(BaseModel):
    id: int
    run_date: date
    question: str
    platform_code: str
    platform_name: str
    mention_position: int | None  # 本品在回答里第几个被推荐；未提及为 null
    sentiment: str | None
    quadrant: Quadrant
    references: int  # 回答列出的信源数
    own_references: int  # 其中是我方内容的
    own_cited: int  # 我方内容被引用的
    has_screenshot: bool


class ClientQuestionOption(BaseModel):
    id: int
    text: str


class ClientAnswerPage(BaseModel):
    window: ClientWindow
    items: list[ClientAnswerItem]
    total: int
    page: int
    page_size: int
    questions: list[ClientQuestionOption]  # 窗口内有回答的问题，供筛选


@router.get("/monitor/answers")
def answers(
    access: ClientDep,
    brand_id: BrandQuery,
    days: int = Query(default=7, ge=1, le=92),
    platform: str | None = Query(default=None, max_length=40),
    question_id: int | None = Query(default=None, ge=1),
    mentioned: bool | None = None,
    quadrant: Quadrant | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> ClientAnswerPage:
    s = access.session
    _brand(access, brand_id)
    start, end, _ = metrics.resolve_window(s, brand_id, None, days)
    refs = analysis.ref_stats(start, end)
    quad = analysis.quadrant_case(refs.c.own_cited, refs.c.own, AE.mention_position).label("quadrant")
    q = (
        select(
            AE.id, AE.run_date, Question.text, AE.platform_code, AE.mention_position, AE.sentiment, quad,
            RawAnswer.screenshot_oss_key, func.coalesce(refs.c.total, 0).label("refs_total"),
            func.coalesce(refs.c.own, 0).label("refs_own"), func.coalesce(refs.c.own_cited, 0).label("refs_own_cited"),
        )
        .select_from(answer_effective)
        .join(Question, Question.id == AE.question_id)
        .join(RawAnswer, (RawAnswer.id == AE.id) & (RawAnswer.run_date == AE.run_date))
        .outerjoin(refs, (refs.c.answer_id == AE.id) & (refs.c.run_date == AE.run_date))
        .where(AE.brand_id == brand_id, AE.run_date.between(start, end), Question.tier.in_(metrics.CUSTOMER_TIERS))
    )  # fmt: skip
    question_options = s.execute(
        select(Question.id, Question.text).where(Question.id.in_(q.with_only_columns(AE.question_id).distinct()))
        .order_by(Question.id)
    ).all()  # fmt: skip
    if platform:
        q = q.where(AE.platform_code == platform)
    if question_id is not None:
        q = q.where(AE.question_id == question_id)
    if mentioned is not None:
        q = q.where(AE.mention_position.is_not(None) if mentioned else AE.mention_position.is_(None))
    if quadrant is not None:
        q = q.where(quad == quadrant)
    total = s.scalar(select(func.count()).select_from(q.subquery())) or 0
    names = _platform_names(s)
    rows = s.execute(q.order_by(AE.run_date.desc(), AE.id.desc()).offset((page - 1) * page_size).limit(page_size))
    return ClientAnswerPage(
        window=ClientWindow(start=start, end=end), total=total, page=page, page_size=page_size,
        questions=[ClientQuestionOption(id=i, text=t) for i, t in question_options],
        items=[
            ClientAnswerItem(
                id=r.id, run_date=r.run_date, question=r.text, platform_code=r.platform_code,
                platform_name=names.get(r.platform_code, r.platform_code), mention_position=r.mention_position,
                sentiment=r.sentiment, quadrant=r.quadrant, references=r.refs_total, own_references=r.refs_own,
                own_cited=r.refs_own_cited, has_screenshot=bool(r.screenshot_oss_key),
            )
            for r in rows
        ],
    )  # fmt: skip


class ClientReference(BaseModel):
    index: int | None
    title: str | None
    url: str
    domain: str
    site: str | None
    is_cited: bool
    owner: Literal["own", "competitor", "third"]  # 三色：我方 / 竞品 / 第三方


class ClientRanking(BaseModel):
    brand_name: str
    rank: int | None
    is_own: bool
    is_competitor: bool


class ClientAnswerDetail(BaseModel):
    id: int
    run_date: date
    question: str
    platform_code: str
    platform_name: str
    answer_text: str | None
    mention_position: int | None
    sentiment: str | None
    mention_context: str | None
    quadrant: Quadrant
    highlight_own: list[str]  # 原文高亮：本品牌名与别名
    highlight_competitors: list[str]
    references: list[ClientReference]
    rankings: list[ClientRanking]
    screenshot_url: str | None  # 10 分钟签名链接，签发前已按当前账号校验能否看这条回答（《技术方案》§5）
    screenshot_status: Literal["ready", "pending", "none"]
    completed_at: datetime | None


@router.get("/monitor/answers/{answer_id}")
def answer_detail(access: ClientDep, brand_id: BrandQuery, answer_id: int = Path(ge=1)) -> ClientAnswerDetail:
    s = access.session
    _brand(access, brand_id)
    ra = s.scalar(select(RawAnswer).where(RawAnswer.id == answer_id, RawAnswer.brand_id == brand_id))
    question = s.get(Question, ra.question_id) if ra else None
    if ra is None or question is None or question.tier not in metrics.CUSTOMER_TIERS:
        raise NotFound()  # 对照组问题是内部基线，不进客户的问答明细
    position, sentiment = s.execute(
        select(AE.mention_position, AE.sentiment).where(AE.id == ra.id, AE.run_date == ra.run_date)
    ).one()
    child = {"answer_id": ra.id, "run_date": ra.run_date}
    refs = list(s.scalars(select(AnswerReference).filter_by(**child).order_by(AnswerReference.ref_index)))
    own_cited = any(r.owner_type == "own" and r.is_cited for r in refs)
    own = any(r.owner_type == "own" for r in refs)
    mentioned = position is not None
    quadrant = (
        ("ideal" if mentioned else "cited_no_brand") if own_cited else ("found_not_cited" if own else "not_found")
    )
    own_terms, comp_terms = analysis.brand_terms(s, brand_id)
    key = ra.screenshot_oss_key
    status = "pending" if key is None else ("none" if key == "" else "ready")
    return ClientAnswerDetail(
        id=ra.id, run_date=ra.run_date, question=question.text, platform_code=ra.platform_code,
        platform_name=_platform_names(s).get(ra.platform_code, ra.platform_code), answer_text=ra.answer_text,
        mention_position=position, sentiment=sentiment, mention_context=ra.mention_context, quadrant=quadrant,
        highlight_own=own_terms, highlight_competitors=comp_terms,
        references=[
            ClientReference(index=r.ref_index, title=r.title, url=r.url, domain=r.domain, site=r.site,
                            is_cited=r.is_cited, owner=r.owner_type or "third")
            for r in refs
        ],
        rankings=[
            ClientRanking(brand_name=b.brand_name, rank=b.rank, is_own=b.is_own, is_competitor=b.is_known_competitor)
            for b in s.scalars(select(AnswerBrandRanking).filter_by(**child).order_by(AnswerBrandRanking.rank))
        ],
        screenshot_url=get_storage().signed_url(key) if status == "ready" else None, screenshot_status=status,
        completed_at=ra.completed_at,
    )  # fmt: skip


# ---- 竞品 ---------------------------------------------------------------------------------


class ClientBoardRow(BaseModel):
    name: str
    kind: Literal["own", "competitor", "other"]
    appearance: ClientRate  # 上榜（本品为被提及）的回答数 / 有效回答数
    avg_rank: float | None
    top1: int
    top3: int
    ahead_of_own: int  # 排在本品前面的回答数


class ClientPlatformLeaders(BaseModel):
    platform_code: str
    platform_name: str
    answers: int
    leaders: list[ClientBoardRow]


class ClientWordTag(BaseModel):
    word: str  # AI 回答里评价本品的词
    count: int
    previous: int
    rising: bool
    platforms: list[str]
    contexts: list[str]


class ClientCompetitorsOut(BaseModel):
    window: ClientWindow
    answers: int
    board: list[ClientBoardRow]
    by_platform: list[ClientPlatformLeaders]
    praise: list[ClientWordTag]
    criticism: list[ClientWordTag]


def _board_row(b: competition.BrandStat, n: int, brand_name: str) -> ClientBoardRow:
    return ClientBoardRow(
        name=brand_name if b.kind == "own" else b.name, kind=b.kind,
        appearance=ClientRate(value=metrics.ratio(b.answers, n), x=b.answers, n=n), avg_rank=b.avg_rank,
        top1=b.top1, top3=b.top3, ahead_of_own=b.ahead_of_own,
    )  # fmt: skip


@router.get("/monitor/competitors")
def competitors(
    access: ClientDep, brand_id: BrandQuery, days: int = Query(default=30, ge=1, le=90)
) -> ClientCompetitorsOut:
    s = access.session
    brand = _brand(access, brand_id)
    start, end, _ = metrics.resolve_window(s, brand_id, None, days)
    f = Filters(brand_id, start, end)
    board, total = competition.ranking_board(s, f)
    valid = {k[0]: c.n for k, c in metrics.aggregate(s, f, ["platform_code"]).items()}
    names = _platform_names(s)
    rows = {b.key: b for b in board}
    tags = competition.keyword_tags(s, f)

    def tag(t: competition.KeywordTag) -> ClientWordTag:
        return ClientWordTag(word=t.keyword, count=t.count, previous=t.previous, rising=t.rising,
                             platforms=[names.get(p, p) for p in t.platforms], contexts=t.contexts)  # fmt: skip

    def only(b: competition.BrandStat, platform: str) -> competition.BrandStat:
        return competition.BrandStat(
            key=b.key, name=b.name, kind=b.kind, answers=b.platforms.get(platform, 0), rank_sum=b.rank_sum,
            ranked=b.ranked, top1=b.top1, top3=b.top3, ahead_of_own=b.ahead_of_own,
        )  # fmt: skip

    return ClientCompetitorsOut(
        window=ClientWindow(start=start, end=end), answers=total.n,
        board=[_board_row(b, total.n, brand.name) for b in board[:21]],
        by_platform=[
            ClientPlatformLeaders(
                platform_code=p, platform_name=names.get(p, p), answers=valid.get(p, 0),
                leaders=[_board_row(only(rows[k], p), valid.get(p, 0), brand.name) for k, _ in leaders],
            )
            for p, leaders in sorted(competition.group_by_platform(board).items())
        ],
        praise=[tag(t) for t in tags["positive"]], criticism=[tag(t) for t in tags["negative"]],
    )  # fmt: skip


# ---- 作品效果 ------------------------------------------------------------------------------


class ClientArticleRow(BaseModel):
    title: str | None
    url: str
    platform_type: str | None
    published_at: datetime | None
    referenced: int  # 被 AI 搜到的回答数
    cited: int  # 被引用的回答数
    cited_with_mention: int  # 被引用且带出了品牌
    citation_rate: ClientRate  # 被引用 / 同期有效回答
    days_to_referenced: int | None  # 收录滞后期：发文后几天首次被搜到 / 被引用 / 带出品牌
    days_to_cited: int | None
    days_to_mention: int | None
    daily_cited: list[int]


class ClientArticlesOut(BaseModel):
    window: ClientWindow
    answers: int
    items: list[ClientArticleRow]


@router.get("/tracking/articles")
def articles(access: ClientDep, brand_id: BrandQuery, days: int = Query(default=30, ge=1, le=180)) -> ClientArticlesOut:
    """只含已经发布出去的文章（article_url 只登记已发布的链接）；草稿、待审、排期中的一概不在这里。"""
    s = access.session
    _brand(access, brand_id)
    start, end, _ = metrics.resolve_window(s, brand_id, None, days)
    valid = metrics.total(s, Filters(brand_id, start, end)).n
    window_rows: dict[int, list] = defaultdict(list)
    for r in analysis.article_reference_rows(s, brand_id, start, end, metrics.CUSTOMER_TIERS):
        window_rows[r.article_url_id].append(r)
    history: dict[int, list] = defaultdict(list)
    for r in analysis.article_reference_rows(s, brand_id, None, None, metrics.CUSTOMER_TIERS):
        history[r.article_url_id].append(r)
    span = [start + timedelta(days=i) for i in range(days)]
    published = s.scalars(
        select(ArticleUrl).where(ArticleUrl.brand_id == brand_id)
        .order_by(ArticleUrl.published_at.desc().nulls_last(), ArticleUrl.id.desc())
    ).all()  # fmt: skip
    items = []
    for au in published:
        rows = window_rows.get(au.id, [])
        stats = analysis.citation_stats(rows, valid)
        ms = analysis.milestones(au.published_at, history.get(au.id, []))
        cited_days = Counter(r.run_date for r in {(r.answer_id, r.run_date): r for r in rows}.values() if r.is_cited)
        items.append(ClientArticleRow(
            title=au.title, url=au.url, platform_type=au.platform_type, published_at=au.published_at,
            referenced=stats.referenced, cited=stats.cited, cited_with_mention=stats.cited_with_mention,
            citation_rate=ClientRate(value=stats.citation_rate, x=stats.cited, n=valid),
            days_to_referenced=ms.days_to_referenced, days_to_cited=ms.days_to_cited,
            days_to_mention=ms.days_to_mention, daily_cited=[cited_days.get(d, 0) for d in span],
        ))  # fmt: skip
    return ClientArticlesOut(window=ClientWindow(start=start, end=end), answers=valid, items=items)
