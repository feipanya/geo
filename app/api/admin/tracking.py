"""作品引用追踪（E-11）与外部已发布文章登记（F-18），《API 接口规范》§6。

MVP 阶段文章在系统外发布：登记 URL、发布时间、目标问题后即进入引用追踪。登记后同一事务里
重算该品牌历史信源（B-19），发布前就已经被引用过的记录也能对上。
系统内发布（F-14）上线后由发布流程自动写 article_url，不走这里。
"""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.admin.common import brand_or_404, flush_or_conflict, platform_names, resolve_window
from app.api.admin.monitoring import WindowOut
from app.api.deps import WorkspaceAccess, require
from app.core.errors import NotFound, Unprocessable
from app.core.timeutil import BIZ_TZ, utcnow
from app.core.urlnorm import SHORT_LINK_HOSTS, host_of, normalize_url
from app.db.models import Article, ArticleUrl, Question
from app.services import analysis, metrics
from app.services.monitoring import sources
from app.services.permissions import Perm

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}/tracking", tags=["tracking"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanEdit = Annotated[WorkspaceAccess, Depends(require(Perm.EDIT_KNOWLEDGE))]
BrandId = Annotated[int, Path(ge=1)]
ArticleUrlId = Annotated[int, Path(ge=1)]
PlatformType = Literal["official_site", "wechat_mp", "zhihu", "baijiahao", "bilibili", "toutiao", "other"]


class ExternalArticleIn(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    title: str = Field(min_length=1, max_length=300)
    published_at: datetime = Field(description="发布时间，滞后期与 Before/After 的起点，补不回来，务必填准")
    target_question_id: int | None = Field(default=None, ge=1)
    platform_type: PlatformType | None = None


class ExternalArticlePatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    published_at: datetime | None = None
    target_question_id: int | None = Field(default=None, ge=1)
    platform_type: PlatformType | None = None


class TrackedArticleOut(BaseModel):
    id: int  # article_url.id
    article_id: int | None
    url: str
    url_normalized: str
    title: str | None
    platform_type: str | None
    published_at: datetime | None
    target_question_id: int | None
    target_question: str | None
    link_status: str
    source: str  # external（F-18 登记）/ system（系统内发布）


def _question_or_422(access: WorkspaceAccess, brand_id: int, question_id: int | None) -> Question | None:
    if question_id is None:
        return None
    q = access.session.get(Question, question_id)  # 先在作用域会话里读一遍（《开发执行方案》§1.3 ⑤）
    if q is None or q.brand_id != brand_id or q.deleted_at is not None:
        raise Unprocessable("目标问题不存在或不属于该品牌")
    return q


def _tracked_or_404(access: WorkspaceAccess, brand_id: int, article_url_id: int) -> ArticleUrl:
    au = access.session.get(ArticleUrl, article_url_id)
    if au is None or au.brand_id != brand_id:
        raise NotFound()
    return au


def tracked_out(access: WorkspaceAccess, au: ArticleUrl) -> TrackedArticleOut:
    article = access.session.get(Article, au.article_id) if au.article_id else None
    q = access.session.get(Question, article.target_question_id) if article and article.target_question_id else None
    return TrackedArticleOut(
        id=au.id, article_id=au.article_id, url=au.url, url_normalized=au.url_normalized, title=au.title,
        platform_type=au.platform_type, published_at=au.published_at,
        target_question_id=q.id if q else None, target_question=q.text if q else None, link_status=au.link_status,
        source="external" if article is None or article.source_type == "manual" else "system",
    )  # fmt: skip


@router.post("/articles", status_code=201)
def register_external_article(body: ExternalArticleIn, access: CanEdit, brand_id: BrandId) -> TrackedArticleOut:
    """F-18：登记一篇在系统外发布的文章。同一链接（规范化后）在一个客户下只能登记一次。"""
    brand_or_404(access, brand_id)
    if host_of(body.url if "://" in body.url else "https://" + body.url) in SHORT_LINK_HOSTS:
        raise Unprocessable("请填写展开后的原文链接，短链无法与信源比对", code="SHORT_LINK")
    if body.published_at.tzinfo is None:
        raise Unprocessable("发布时间必须带时区（《API 接口规范》§1.6）")
    _question_or_422(access, brand_id, body.target_question_id)
    url_normalized = normalize_url(body.url)
    article = Article(
        workspace_id=access.workspace_id, brand_id=brand_id, title=body.title.strip(), status="published",
        source_type="manual", target_question_id=body.target_question_id, created_by=access.user.id,
    )  # fmt: skip
    access.session.add(article)
    access.session.flush()
    au = ArticleUrl(
        workspace_id=access.workspace_id, article_id=article.id, brand_id=brand_id, platform_type=body.platform_type,
        url=body.url.strip(), url_normalized=url_normalized, title=body.title.strip(), published_at=body.published_at,
    )  # fmt: skip
    access.session.add(au)
    flush_or_conflict(access, "这篇文章已经登记过")
    sources.reclassify(access.session, brand_id)
    return tracked_out(access, au)


@router.patch("/articles/{article_url_id}")
def update_external_article(
    body: ExternalArticlePatch, access: CanEdit, brand_id: BrandId, article_url_id: ArticleUrlId
) -> TrackedArticleOut:
    """改标题、发布时间、目标问题。链接本身不能改：登记错了就删掉重登，免得追踪数据张冠李戴。"""
    brand_or_404(access, brand_id)
    au = _tracked_or_404(access, brand_id, article_url_id)
    changes = body.model_dump(exclude_unset=True)
    article = access.session.get(Article, au.article_id) if au.article_id else None
    if changes.get("published_at") is not None and changes["published_at"].tzinfo is None:
        raise Unprocessable("发布时间必须带时区（《API 接口规范》§1.6）")
    if changes.get("title"):
        au.title = changes["title"].strip()
        if article:
            article.title = au.title
    if changes.get("published_at"):
        au.published_at = changes["published_at"]
    if "platform_type" in changes:
        au.platform_type = changes["platform_type"]
    if "target_question_id" in changes and article is not None:
        _question_or_422(access, brand_id, changes["target_question_id"])
        article.target_question_id = changes["target_question_id"]
    if article is not None:
        article.updated_at = utcnow()
    access.session.flush()
    return tracked_out(access, au)


@router.delete("/articles/{article_url_id}", status_code=204)
def delete_external_article(access: CanEdit, brand_id: BrandId, article_url_id: ArticleUrlId) -> None:
    """取消追踪：删除链接；登记产生的文章记录软删除。历史信源随之重算为非自有。"""
    brand_or_404(access, brand_id)
    au = _tracked_or_404(access, brand_id, article_url_id)
    article = access.session.get(Article, au.article_id) if au.article_id else None
    if article is not None and article.source_type == "manual":
        article.deleted_at = utcnow()
    access.session.delete(au)
    access.session.flush()
    sources.reclassify(access.session, brand_id)


def list_tracked(access: WorkspaceAccess, brand_id: int) -> list[ArticleUrl]:
    return list(
        access.session.scalars(
            select(ArticleUrl)
            .where(ArticleUrl.brand_id == brand_id)
            .order_by(ArticleUrl.published_at.desc().nulls_last(), ArticleUrl.id.desc())
        )
    )


# ---- E-11 作品引用追踪 -----------------------------------------------------------


class CitationStats(BaseModel):
    referenced: int  # 被搜到（出现在信源列表里）的回答数
    cited: int  # 被引用（is_cited）的回答数
    cited_with_mention: int  # 被引用且品牌被提及
    valid_answers: int  # 同期该品牌有效回答数（§9.2「文章被引率」的分母）
    citation_rate: float | None  # cited / valid_answers，即「今日引用 2/3,767 次」的口径


class Milestones(BaseModel):
    """收录滞后期四时点（《技术方案》§10）：发文 → 首次被搜到 → 首次被引用 → 首次带来提及。"""

    published_at: datetime | None
    first_referenced: date | None
    first_cited: date | None
    first_mention: date | None
    days_to_referenced: int | None
    days_to_cited: int | None
    days_to_mention: int | None


class TrackedArticleRow(TrackedArticleOut):
    stats: CitationStats
    milestones: Milestones
    daily_cited: list[int]  # 窗口内每天被引用次数，列表页画迷你趋势


class TrackedListOut(BaseModel):
    window: WindowOut
    valid_answers: int
    items: list[TrackedArticleRow]


def _milestones(au: ArticleUrl, history: list) -> Milestones:
    ref = min((r.run_date for r in history), default=None)
    cited = min((r.run_date for r in history if r.is_cited), default=None)
    mention = min((r.run_date for r in history if r.is_cited and r.mentioned), default=None)
    pub = au.published_at.astimezone(BIZ_TZ).date() if au.published_at else None

    def lag(d: date | None) -> int | None:
        return None if d is None or pub is None else (d - pub).days

    return Milestones(
        published_at=au.published_at, first_referenced=ref, first_cited=cited, first_mention=mention,
        days_to_referenced=lag(ref), days_to_cited=lag(cited), days_to_mention=lag(mention),
    )  # fmt: skip


def _stats(rows: list, valid: int) -> CitationStats:
    answers = {(r.answer_id, r.run_date): r for r in rows}
    cited = [r for r in answers.values() if r.is_cited]
    return CitationStats(
        referenced=len(answers), cited=len(cited), cited_with_mention=sum(1 for r in cited if r.mentioned),
        valid_answers=valid, citation_rate=metrics.ratio(len(cited), valid),
    )  # fmt: skip


@router.get("/articles")
def list_tracked_articles(
    access: CanView,
    brand_id: BrandId,
    end: date | None = None,
    days: int = Query(default=30, ge=1, le=180),
) -> TrackedListOut:
    s = access.session
    brand_or_404(access, brand_id)
    start, end, _ = resolve_window(s, brand_id, end, days)
    valid = metrics.total(s, metrics.Filters(brand_id, start, end)).n
    window_rows = analysis.article_reference_rows(s, brand_id, start, end, metrics.CUSTOMER_TIERS)
    history_rows = analysis.article_reference_rows(s, brand_id, None, None, metrics.CUSTOMER_TIERS)
    by_article: dict[int, list] = defaultdict(list)
    for r in window_rows:
        by_article[r.article_url_id].append(r)
    history: dict[int, list] = defaultdict(list)
    for r in history_rows:
        history[r.article_url_id].append(r)
    span = [start + timedelta(days=i) for i in range(days)]
    items = []
    for au in list_tracked(access, brand_id):
        rows = by_article.get(au.id, [])
        cited_days = Counter(r.run_date for r in {(r.answer_id, r.run_date): r for r in rows}.values() if r.is_cited)
        items.append(TrackedArticleRow(
            **tracked_out(access, au).model_dump(), stats=_stats(rows, valid),
            milestones=_milestones(au, history.get(au.id, [])), daily_cited=[cited_days.get(d, 0) for d in span],
        ))  # fmt: skip
    return TrackedListOut(window=WindowOut(start=start, end=end), valid_answers=valid, items=items)


class DailyPoint(BaseModel):
    run_date: date
    referenced: int
    cited: int
    valid_answers: int


class PlatformCitation(BaseModel):
    platform_code: str
    platform_name: str
    referenced: int
    cited: int
    cited_with_mention: int


class CitingAnswer(BaseModel):
    answer_id: int
    run_date: date
    platform_code: str
    question: str
    is_cited: bool
    mentioned: bool


class TrackedArticleDetail(BaseModel):
    article: TrackedArticleOut
    window: WindowOut
    stats: CitationStats
    milestones: Milestones
    daily: list[DailyPoint]
    by_platform: list[PlatformCitation]
    quadrants: dict[str, int]  # 目标问题的回答里，这篇文章落在哪个象限（没设目标问题时按全部回答）
    quadrant_scope: str
    recent: list[CitingAnswer]


@router.get("/articles/{article_url_id}")
def get_tracked_article(
    access: CanView,
    brand_id: BrandId,
    article_url_id: ArticleUrlId,
    end: date | None = None,
    days: int = Query(default=30, ge=1, le=180),
) -> TrackedArticleDetail:
    s = access.session
    brand_or_404(access, brand_id)
    au = _tracked_or_404(access, brand_id, article_url_id)
    start, end, _ = resolve_window(s, brand_id, end, days)
    f = metrics.Filters(brand_id, start, end)
    rows = analysis.article_reference_rows(s, brand_id, start, end, f.tiers, article_url_id=au.id)
    history = analysis.article_reference_rows(s, brand_id, None, None, f.tiers, article_url_id=au.id)
    answers = {(r.answer_id, r.run_date): r for r in rows}
    daily_valid = {k[0]: c.n for k, c in metrics.aggregate(s, f, ["run_date"]).items()}
    names = platform_names(s)
    per_day: dict[date, list] = defaultdict(list)
    per_platform: dict[str, list] = defaultdict(list)
    for r in answers.values():
        per_day[r.run_date].append(r)
        per_platform[r.platform_code].append(r)
    article = access.session.get(Article, au.article_id) if au.article_id else None
    target = article.target_question_id if article else None
    scope_f = metrics.Filters(brand_id, start, end, question_id=target)
    scope_total = metrics.total(s, scope_f).n
    scoped = [r for r in answers.values() if target is None or r.question_id == target]
    cited = [r for r in scoped if r.is_cited]
    quadrants = {
        "ideal": sum(1 for r in cited if r.mentioned),
        "cited_no_brand": sum(1 for r in cited if not r.mentioned),
        "found_not_cited": len(scoped) - len(cited),
        "not_found": max(scope_total - len(scoped), 0),
    }
    texts = dict(s.execute(select(Question.id, Question.text).where(Question.brand_id == brand_id)).all())
    recent = sorted(answers.values(), key=lambda r: (r.run_date, r.answer_id), reverse=True)[:20]
    return TrackedArticleDetail(
        article=tracked_out(access, au), window=WindowOut(start=start, end=end),
        stats=_stats(rows, metrics.total(s, f).n), milestones=_milestones(au, history),
        daily=[
            DailyPoint(run_date=d, referenced=len(per_day.get(d, [])),
                       cited=sum(1 for r in per_day.get(d, []) if r.is_cited), valid_answers=daily_valid.get(d, 0))
            for d in (start + timedelta(days=i) for i in range(days))
        ],
        by_platform=[
            PlatformCitation(platform_code=p, platform_name=names.get(p, p), referenced=len(rs),
                             cited=sum(1 for r in rs if r.is_cited),
                             cited_with_mention=sum(1 for r in rs if r.is_cited and r.mentioned))
            for p, rs in sorted(per_platform.items())
        ],
        quadrants=quadrants, quadrant_scope="target_question" if target else "all_questions",
        recent=[
            CitingAnswer(answer_id=r.answer_id, run_date=r.run_date, platform_code=r.platform_code,
                         question=texts.get(r.question_id, ""), is_cited=r.is_cited, mentioned=r.mentioned)
            for r in recent
        ],
    )  # fmt: skip
