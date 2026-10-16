"""发布排期与闭环（F-12 – F-15，《开发执行方案》§6 M4 第 5 批口径）。

- 节奏限流按账号算：同一业务日（北京时间）的有效排期不超过日上限；与同账号任何一条有效排期的间隔
  不小于最小间隔。已发布的按实际发布时间算，待发布的按排期时间算
- 文章状态跟着排期走：有排期 → scheduled；任一排期回填链接 → published；排期全取消 → approved
- 到期提醒（publish-reminders）：到点推一次；过点 24 小时仍未回填再推一次。先用一条条件 UPDATE
  认领再推送，两个进程同时跑也不会重复推
"""

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import BIZ_TZ, biz_date, utcnow
from app.db.models import Article, Brand, PublishAccount, PublishPlan
from app.db.session import system_session
from app.services import alerts

log = get_logger(__name__)

ACTIVE = ("scheduled", "publishing", "published")
SCHEDULABLE = ("approved", "scheduled", "published")  # 同一篇可以再排到别的账号
PAST_TOLERANCE = timedelta(minutes=10)
OVERDUE = timedelta(hours=24)
PLATFORM_NAMES = {
    "wechat_mp": "公众号", "zhihu": "知乎", "baijiahao": "百家号", "toutiao": "头条",
    "official_site": "官网", "bilibili": "B 站专栏", "other": "其他",
}  # fmt: skip


@dataclass
class NearbyPlan:
    id: int
    article_id: int
    title: str
    at: datetime  # 已发布的是实际发布时间，待发布的是排期时间
    status: str
    same_day: bool
    too_close: bool


@dataclass
class RateCheck:
    day_count: int  # 当天已有的有效排期（不含本条）
    daily_limit: int
    min_interval_minutes: int
    nearby: list[NearbyPlan] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.reasons


def effective_at():  # SQL 表达式：已发布的按实际发布时间
    return func.coalesce(PublishPlan.executed_at, PublishPlan.scheduled_at)


def check_rate(s: Session, account: PublishAccount, at: datetime, *, exclude_plan_id: int | None = None) -> RateCheck:
    day_start = datetime.combine(biz_date(at), time.min, tzinfo=BIZ_TZ)
    day_end = day_start + timedelta(days=1)
    gap = timedelta(minutes=account.min_interval_minutes)
    eff = effective_at()
    q = (
        select(PublishPlan.id, PublishPlan.article_id, Article.title, eff, PublishPlan.status)
        .join(Article, Article.id == PublishPlan.article_id)
        .where(
            PublishPlan.account_id == account.id,
            PublishPlan.status.in_(ACTIVE),
            eff >= min(day_start, at - gap),
            eff < max(day_end, at + gap),
        )
        .order_by(eff)
    )
    if exclude_plan_id is not None:
        q = q.where(PublishPlan.id != exclude_plan_id)
    check = RateCheck(day_count=0, daily_limit=account.daily_limit, min_interval_minutes=account.min_interval_minutes)
    for pid, article_id, title, when, status in s.execute(q):
        same_day = day_start <= when < day_end
        too_close = abs(when - at) < gap
        check.day_count += int(same_day)
        check.nearby.append(NearbyPlan(pid, article_id, title, when, status, same_day, too_close))
    if check.day_count >= account.daily_limit:
        check.reasons.append(f"这个账号当天已有 {check.day_count} 条排期，日上限 {account.daily_limit}")
    for p in check.nearby:
        if p.too_close:
            minutes = int(abs(p.at - at).total_seconds() // 60)
            check.reasons.append(
                f"与《{p.title}》{p.at.astimezone(BIZ_TZ):%m-%d %H:%M} 只隔 {minutes} 分钟，"
                f"最小间隔 {account.min_interval_minutes} 分钟"
            )
    return check


def sync_article_status(s: Session, article: Article) -> None:
    """按有效排期决定文章状态；只在排期相关的状态之间切换。"""
    if article.status not in SCHEDULABLE:
        return
    statuses = set(
        s.scalars(
            select(PublishPlan.status).where(PublishPlan.article_id == article.id, PublishPlan.status.in_(ACTIVE))
        )
    )
    new = "published" if "published" in statuses else "scheduled" if statuses else "approved"
    if new != article.status:
        article.status, article.updated_at = new, utcnow()


def _due_condition(now: datetime):
    first = PublishPlan.reminded_at.is_(None)
    second = and_(
        PublishPlan.scheduled_at <= now - OVERDUE, PublishPlan.reminded_at < PublishPlan.scheduled_at + OVERDUE
    )
    return and_(PublishPlan.status == "scheduled", PublishPlan.scheduled_at <= now, or_(first, second))


def send_reminders(now: datetime | None = None, *, workspace_id: int | None = None) -> int:
    """到点 / 过点 24 小时的排期各推一次提醒；返回推送条数。默认跨客户执行（计划任务），可只处理一个客户。"""
    now = now or utcnow()
    scope = [PublishPlan.workspace_id == workspace_id] if workspace_id is not None else []
    with system_session() as s, s.begin():
        claimed = s.execute(
            update(PublishPlan)
            .where(_due_condition(now), *scope)
            .values(reminded_at=now)
            .returning(PublishPlan.id, PublishPlan.scheduled_at)
        ).all()
        if not claimed:
            return 0
        overdue = {pid for pid, at in claimed if at <= now - OVERDUE}
        rows = s.execute(
            select(PublishPlan, PublishAccount, Article.title, Brand.id, Brand.name)
            .join(PublishAccount, PublishAccount.id == PublishPlan.account_id)
            .join(Article, Article.id == PublishPlan.article_id)
            .join(Brand, Brand.id == Article.brand_id)
            .where(PublishPlan.id.in_([pid for pid, _ in claimed]))
        ).all()
        messages = [
            (
                plan.workspace_id,
                plan.id in overdue,
                f"排期 #{plan.id} {'过点 24 小时未回填' if plan.id in overdue else '到点'}：《{title}》",
                f"{brand_name} · {PLATFORM_NAMES.get(acc.platform_type, acc.platform_type)}「{acc.account_name}」"
                f" · 计划 {plan.scheduled_at.astimezone(BIZ_TZ):%m-%d %H:%M}\n"
                f"在发布页复制正文发到平台后回填链接：/w/{plan.workspace_id}/b/{brand_id}/publish",
            )
            for plan, acc, title, brand_id, brand_name in rows
        ]
    for workspace_id, is_overdue, title, message in messages:
        level = alerts.Level.MEDIUM if is_overdue else alerts.Level.LOW
        alerts.raise_alert("publish_due", level, title, message, workspace_id=workspace_id)
    log.info("publish_reminders", sent=len(messages), overdue=len(overdue))
    return len(messages)
