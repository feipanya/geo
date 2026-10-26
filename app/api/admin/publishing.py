"""发布排期与闭环（F-12 – F-15，《API 接口规范》§6）。

半自动发布：排期 → 到点提醒 → 运营复制正文发到平台 → 回填链接即完成发布，同一事务里写 article_url
进引用追踪（F-14 的退出标准「无人工填链接」：发布动作本身就是登记，不存在另去追踪页填链接的环节）。

- 权限：SCHEDULE_PUBLISH（owner、operator）；审核员与客户看不到
- 节奏限流后端强校验：新建、改期都校验，超限 409 `RATE_LIMIT`，detail 里给出冲突的排期；
  `validate` 只校验不写入，前端选时间时即时提示
"""

from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.admin.common import brand_or_404, csv_param, flush_or_conflict
from app.api.deps import WorkspaceAccess, require
from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.timeutil import BIZ_TZ, biz_date, utcnow
from app.core.urlnorm import SHORT_LINK_HOSTS, host_of, normalize_url
from app.db.models import Article, ArticleUrl, PublishAccount, PublishPlan
from app.services import publishing
from app.services.monitoring import sources
from app.services.permissions import Perm, allowed

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}", tags=["publishing"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
BrandId = Annotated[int, Path(ge=1)]
AccountId = Annotated[int, Path(ge=1)]
PlanId = Annotated[int, Path(ge=1)]
PlatformType = Literal["wechat_mp", "zhihu", "baijiahao", "toutiao", "official_site", "bilibili", "other"]
PLAN_STATUSES = ("scheduled", "publishing", "published", "failed", "cancelled")
MAX_RANGE_DAYS = 93


def _publisher(access: CanView, brand_id: BrandId) -> WorkspaceAccess:
    """先认品牌再认权限：别的客户的品牌一律 404（403 / 404 的差别不能暴露存在性），本客户没有排期权限 403。"""
    brand_or_404(access, brand_id)
    if not allowed(set(access.roles), Perm.SCHEDULE_PUBLISH):
        raise Forbidden()
    return access


CanPublish = Annotated[WorkspaceAccess, Depends(_publisher)]


# ---- 发布账号与节奏限流（F-13） -------------------------------------------------------------


class AccountIn(BaseModel):
    platform_type: PlatformType
    account_name: str = Field(min_length=1, max_length=100)
    daily_limit: int = Field(default=3, ge=1, le=50, description="同一业务日（北京时间）最多几条")
    min_interval_minutes: int = Field(default=120, ge=0, le=1440, description="同账号两次发布的最小间隔")


class AccountPatch(BaseModel):
    account_name: str | None = Field(default=None, min_length=1, max_length=100)
    daily_limit: int | None = Field(default=None, ge=1, le=50)
    min_interval_minutes: int | None = Field(default=None, ge=0, le=1440)
    is_active: bool | None = None


class AccountOut(BaseModel):
    id: int
    platform_type: str
    account_name: str
    daily_limit: int
    min_interval_minutes: int
    is_active: bool
    upcoming: int = Field(description="待发布的排期数")
    published: int = Field(description="已回填链接的排期数")


def _account_or_404(access: WorkspaceAccess, brand_id: int, account_id: int) -> PublishAccount:
    acc = access.session.get(PublishAccount, account_id)
    if acc is None or acc.brand_id != brand_id:
        raise NotFound()
    return acc


def _account_out(access: WorkspaceAccess, acc: PublishAccount) -> AccountOut:
    counts = dict(
        access.session.execute(
            select(PublishPlan.status, func.count())
            .where(PublishPlan.account_id == acc.id, PublishPlan.status.in_(("scheduled", "published")))
            .group_by(PublishPlan.status)
        ).all()
    )
    return AccountOut(
        id=acc.id, platform_type=acc.platform_type, account_name=acc.account_name, daily_limit=acc.daily_limit,
        min_interval_minutes=acc.min_interval_minutes, is_active=acc.is_active,
        upcoming=counts.get("scheduled", 0), published=counts.get("published", 0),
    )  # fmt: skip


def _name_taken(access: WorkspaceAccess, brand_id: int, platform: str, name: str, exclude: int | None = None) -> bool:
    q = select(PublishAccount.id).where(
        PublishAccount.brand_id == brand_id,
        PublishAccount.platform_type == platform,
        PublishAccount.account_name == name,
    )
    if exclude is not None:
        q = q.where(PublishAccount.id != exclude)
    return access.session.scalar(q) is not None


@router.get("/publish-accounts")
def list_accounts(access: CanPublish, brand_id: BrandId) -> list[AccountOut]:
    rows = access.session.scalars(
        select(PublishAccount)
        .where(PublishAccount.brand_id == brand_id)
        .order_by(PublishAccount.is_active.desc(), PublishAccount.platform_type, PublishAccount.id)
    )
    return [_account_out(access, a) for a in rows]


@router.post("/publish-accounts", status_code=201)
def create_account(body: AccountIn, access: CanPublish, brand_id: BrandId) -> AccountOut:
    name = body.account_name.strip()
    if _name_taken(access, brand_id, body.platform_type, name):
        raise Conflict("这个平台下已有同名账号", code="DUPLICATE")
    acc = PublishAccount(
        workspace_id=access.workspace_id, brand_id=brand_id, platform_type=body.platform_type, account_name=name,
        daily_limit=body.daily_limit, min_interval_minutes=body.min_interval_minutes,
    )  # fmt: skip
    access.session.add(acc)
    access.session.flush()
    return _account_out(access, acc)


@router.patch("/publish-accounts/{account_id}")
def update_account(body: AccountPatch, access: CanPublish, brand_id: BrandId, account_id: AccountId) -> AccountOut:
    """改限流不回头动已有排期：只影响之后的新建与改期。停用的账号不能再排，已有排期照常提醒。"""
    acc = _account_or_404(access, brand_id, account_id)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "account_name" in changes:
        changes["account_name"] = changes["account_name"].strip()
        if _name_taken(access, brand_id, acc.platform_type, changes["account_name"], exclude=acc.id):
            raise Conflict("这个平台下已有同名账号", code="DUPLICATE")
    for k, v in changes.items():
        setattr(acc, k, v)
    access.session.flush()
    return _account_out(access, acc)


# ---- 排期（F-12）与限流校验 ----------------------------------------------------------------


class PlanIn(BaseModel):
    article_id: int = Field(ge=1)
    account_id: int = Field(ge=1)
    scheduled_at: datetime = Field(description="必须带时区")


class ValidateIn(PlanIn):
    plan_id: int | None = Field(default=None, ge=1, description="改期时传，校验时排除这条自己")


class PlanPatch(BaseModel):
    scheduled_at: datetime | None = None
    account_id: int | None = Field(default=None, ge=1)


class CompleteIn(BaseModel):
    url: str = Field(min_length=8, max_length=2000, description="平台上的原文链接（展开后的，不收短链）")
    published_at: datetime | None = Field(default=None, description="实际发布时间，默认现在；滞后期从这里算")


class NearbyOut(BaseModel):
    id: int
    article_id: int
    title: str
    at: datetime
    status: str
    same_day: bool
    too_close: bool


class RateCheckOut(BaseModel):
    ok: bool
    reasons: list[str]
    day_count: int = Field(description="这个账号当天已有的有效排期（不含本条）")
    daily_limit: int
    min_interval_minutes: int
    nearby: list[NearbyOut] = Field(description="当天与间隔范围内的有效排期")


class PlanOut(BaseModel):
    id: int
    article_id: int
    article_title: str
    account_id: int
    account_name: str
    platform_type: str
    scheduled_at: datetime
    status: str
    published_url: str | None
    executed_at: datetime | None
    reminded_at: datetime | None
    due: bool = Field(description="到点了还没回填")
    overdue: bool = Field(description="过点 24 小时还没回填")
    article_url_id: int | None = Field(description="回填后登记进引用追踪的那条")


def _rate_out(check: publishing.RateCheck) -> RateCheckOut:
    return RateCheckOut(
        ok=check.ok, reasons=check.reasons, day_count=check.day_count, daily_limit=check.daily_limit,
        min_interval_minutes=check.min_interval_minutes,
        nearby=[NearbyOut(**vars(p)) for p in check.nearby],
    )  # fmt: skip


def _plan_out(access: WorkspaceAccess, plan: PublishPlan, *, now: datetime | None = None) -> PlanOut:
    now = now or utcnow()
    article = access.session.get(Article, plan.article_id)
    acc = access.session.get(PublishAccount, plan.account_id)
    au_id = None
    if plan.published_url:
        au_id = access.session.scalar(
            select(ArticleUrl.id).where(ArticleUrl.url_normalized == normalize_url(plan.published_url))
        )
    waiting = plan.status == "scheduled"
    return PlanOut(
        id=plan.id, article_id=plan.article_id, article_title=article.title, account_id=acc.id,
        account_name=acc.account_name, platform_type=acc.platform_type, scheduled_at=plan.scheduled_at,
        status=plan.status, published_url=plan.published_url, executed_at=plan.executed_at,
        reminded_at=plan.reminded_at, due=waiting and plan.scheduled_at <= now,
        overdue=waiting and plan.scheduled_at <= now - publishing.OVERDUE, article_url_id=au_id,
    )  # fmt: skip


def _plan_or_404(access: WorkspaceAccess, brand_id: int, plan_id: int) -> PublishPlan:
    plan = access.session.get(PublishPlan, plan_id)
    article = access.session.get(Article, plan.article_id) if plan else None
    if plan is None or article is None or article.brand_id != brand_id:
        raise NotFound()
    return plan


def _when(at: datetime, *, now: datetime) -> datetime:
    if at.tzinfo is None:
        raise Unprocessable("排期时间必须带时区（《API 接口规范》§1.6）")
    if at < now - publishing.PAST_TOLERANCE:
        raise Unprocessable("不能排到过去；已经在平台上发了的，排到现在再立即回填链接", code="PAST_TIME")
    return at


def _target_account(access: WorkspaceAccess, brand_id: int, account_id: int) -> PublishAccount:
    acc = access.session.get(PublishAccount, account_id)
    if acc is None or acc.brand_id != brand_id:
        raise Unprocessable("发布账号不存在或不属于该品牌")
    if not acc.is_active:
        raise Unprocessable("这个账号已停用", code="ACCOUNT_INACTIVE")
    return acc


def _target_article(access: WorkspaceAccess, brand_id: int, article_id: int) -> Article:
    a = access.session.get(Article, article_id)
    if a is None or a.brand_id != brand_id or a.deleted_at is not None:
        raise Unprocessable("文章不存在或不属于该品牌")
    if a.status not in publishing.SCHEDULABLE:
        raise Conflict("只有审核通过的文章能排期", code="NOT_APPROVED")
    return a


def _already_planned(access: WorkspaceAccess, article_id: int, account_id: int, exclude: int | None = None) -> bool:
    q = select(PublishPlan.id).where(
        PublishPlan.article_id == article_id,
        PublishPlan.account_id == account_id,
        PublishPlan.status.in_(publishing.ACTIVE),
    )
    if exclude is not None:
        q = q.where(PublishPlan.id != exclude)
    return access.session.scalar(q) is not None


def _enforce(check: publishing.RateCheck) -> None:
    if not check.ok:
        raise Conflict("；".join(check.reasons), code="RATE_LIMIT", detail=_rate_out(check).model_dump(mode="json"))


@router.get("/publish-plans")
def list_plans(
    access: CanPublish,
    brand_id: BrandId,
    start: Annotated[date | None, Query(alias="from", description="业务日（北京时间），默认 7 天前")] = None,
    end: Annotated[date | None, Query(alias="to", description="业务日（含），默认 30 天后")] = None,
    status: Annotated[str | None, Query(description="逗号分隔；默认不含已取消")] = None,
) -> list[PlanOut]:
    """日历数据：按排期时间落在业务日区间内（北京时间）筛选。"""
    today = biz_date()
    start, end = start or today - timedelta(days=7), end or today + timedelta(days=30)
    if end < start or (end - start).days > MAX_RANGE_DAYS:
        raise Unprocessable(f"日期区间不合法（最长 {MAX_RANGE_DAYS} 天）")
    statuses = csv_param(status, PLAN_STATUSES) or tuple(s for s in PLAN_STATUSES if s != "cancelled")
    lo = datetime.combine(start, time.min, tzinfo=BIZ_TZ)
    hi = datetime.combine(end + timedelta(days=1), time.min, tzinfo=BIZ_TZ)
    plans = access.session.scalars(
        select(PublishPlan)
        .join(Article, Article.id == PublishPlan.article_id)
        .where(
            Article.brand_id == brand_id,
            PublishPlan.status.in_(statuses),
            PublishPlan.scheduled_at >= lo,
            PublishPlan.scheduled_at < hi,
        )
        .order_by(PublishPlan.scheduled_at, PublishPlan.id)
    )
    now = utcnow()
    return [_plan_out(access, p, now=now) for p in plans]


@router.get("/publish-plans/due")
def due_plans(access: CanPublish, brand_id: BrandId) -> list[PlanOut]:
    """到点还没回填链接的排期（最早的在前）。过点 24 小时的也进总览待办。"""
    now = utcnow()
    plans = access.session.scalars(
        select(PublishPlan)
        .join(Article, Article.id == PublishPlan.article_id)
        .where(Article.brand_id == brand_id, PublishPlan.status == "scheduled", PublishPlan.scheduled_at <= now)
        .order_by(PublishPlan.scheduled_at)
    )
    return [_plan_out(access, p, now=now) for p in plans]


@router.post("/publish-plans/validate")
def validate_plan(body: ValidateIn, access: CanPublish, brand_id: BrandId) -> RateCheckOut:
    """只校验节奏限流，不写入；账号、文章、时间本身的问题照常返回 422 / 409。"""
    _when(body.scheduled_at, now=utcnow())
    acc = _target_account(access, brand_id, body.account_id)
    exclude = None
    if body.plan_id is not None:
        exclude = _plan_or_404(access, brand_id, body.plan_id).id
    else:
        _target_article(access, brand_id, body.article_id)
    return _rate_out(publishing.check_rate(access.session, acc, body.scheduled_at, exclude_plan_id=exclude))


@router.post("/publish-plans", status_code=201)
def create_plan(body: PlanIn, access: CanPublish, brand_id: BrandId) -> PlanOut:
    at = _when(body.scheduled_at, now=utcnow())
    article = _target_article(access, brand_id, body.article_id)
    acc = _target_account(access, brand_id, body.account_id)
    if _already_planned(access, article.id, acc.id):
        raise Conflict("这篇文章在这个账号上已经有排期了", code="DUPLICATE")
    _enforce(publishing.check_rate(access.session, acc, at))
    plan = PublishPlan(
        workspace_id=access.workspace_id, article_id=article.id, account_id=acc.id, scheduled_at=at,
        created_by=access.user.id,
    )  # fmt: skip
    access.session.add(plan)
    flush_or_conflict(access, "这篇文章在这个账号上已经有排期了")
    publishing.sync_article_status(access.session, article)
    return _plan_out(access, plan)


@router.patch("/publish-plans/{plan_id}")
def reschedule_plan(body: PlanPatch, access: CanPublish, brand_id: BrandId, plan_id: PlanId) -> PlanOut:
    """改期 / 换账号，同样过限流；改了时间就重新提醒。"""
    plan = _plan_or_404(access, brand_id, plan_id)
    if plan.status != "scheduled":
        raise Conflict("只有待发布的排期能改", code="NOT_SCHEDULED")
    at = _when(body.scheduled_at, now=utcnow()) if body.scheduled_at else plan.scheduled_at
    acc = _target_account(access, brand_id, body.account_id or plan.account_id)
    if acc.id != plan.account_id and _already_planned(access, plan.article_id, acc.id, exclude=plan.id):
        raise Conflict("这篇文章在这个账号上已经有排期了", code="DUPLICATE")
    _enforce(publishing.check_rate(access.session, acc, at, exclude_plan_id=plan.id))
    if at != plan.scheduled_at:
        plan.reminded_at = None
    plan.scheduled_at, plan.account_id = at, acc.id
    flush_or_conflict(access, "这篇文章在这个账号上已经有排期了")
    return _plan_out(access, plan)


@router.post("/publish-plans/{plan_id}/cancel")
def cancel_plan(access: CanPublish, brand_id: BrandId, plan_id: PlanId) -> PlanOut:
    """取消待发布的排期；文章没有其它有效排期时退回「审核通过」。已发布的不能取消（到作品追踪里处理）。"""
    plan = _plan_or_404(access, brand_id, plan_id)
    if plan.status != "scheduled":
        raise Conflict("只有待发布的排期能取消", code="NOT_SCHEDULED")
    plan.status = "cancelled"
    access.session.flush()
    publishing.sync_article_status(access.session, access.session.get(Article, plan.article_id))
    return _plan_out(access, plan)


@router.post("/publish-plans/{plan_id}/complete")
def complete_plan(body: CompleteIn, access: CanPublish, brand_id: BrandId, plan_id: PlanId) -> PlanOut:
    """★ 回填发布链接 = 完成发布（F-14 / F-15）：同一事务里登记 article_url 进引用追踪，并重算历史信源。"""
    plan = _plan_or_404(access, brand_id, plan_id)
    if plan.status != "scheduled":
        raise Conflict("这条排期已经完成或取消了", code="NOT_SCHEDULED")
    url = body.url.strip()
    if not url.lower().startswith(("http://", "https://")):
        raise Unprocessable("请填写完整的链接（http:// 或 https:// 开头）", code="BAD_URL")
    if host_of(url) in SHORT_LINK_HOSTS:
        raise Unprocessable("请填写展开后的原文链接，短链无法与信源比对", code="SHORT_LINK")
    now = utcnow()
    published_at = body.published_at or now
    if published_at.tzinfo is None:
        raise Unprocessable("发布时间必须带时区（《API 接口规范》§1.6）")
    if published_at > now + publishing.PAST_TOLERANCE:
        raise Unprocessable("发布时间不能晚于现在", code="FUTURE_TIME")
    url_normalized = normalize_url(url)
    existing = access.session.scalar(select(ArticleUrl).where(ArticleUrl.url_normalized == url_normalized))
    if existing is not None:
        raise Conflict(f"这个链接已经登记过（《{existing.title or existing.url}》），请检查是否填错", code="URL_TAKEN")
    article = access.session.get(Article, plan.article_id)
    acc = access.session.get(PublishAccount, plan.account_id)
    au = ArticleUrl(
        workspace_id=access.workspace_id, article_id=article.id, brand_id=brand_id, platform_type=acc.platform_type,
        account_id=acc.id, url=url, url_normalized=url_normalized, title=article.title, published_at=published_at,
    )  # fmt: skip
    access.session.add(au)
    plan.status, plan.published_url, plan.executed_at = "published", url, published_at
    plan.published_by = access.user.id
    flush_or_conflict(access, "这个链接已经登记过")
    publishing.sync_article_status(access.session, article)
    sources.reclassify(access.session, brand_id)  # 发布前就被 AI 引用过的历史信源也能对上（B-19）
    return _plan_out(access, plan, now=now)
