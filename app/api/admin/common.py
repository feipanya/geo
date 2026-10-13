"""管理端端点共用的小工具。"""

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceAccess
from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.timeutil import biz_date
from app.db.models import Brand, PlatformDict
from app.services import metrics


def brand_or_404(access: WorkspaceAccess, brand_id: int) -> Brand:
    """作用域会话受 RLS 约束：别的客户的品牌读不到，统一 404。"""
    brand = access.session.get(Brand, brand_id)
    if brand is None or brand.deleted_at is not None:
        raise NotFound()
    return brand


def flush_or_conflict(access: WorkspaceAccess, message: str) -> None:
    """唯一约束冲突转成 409；用 savepoint，冲突时不污染外层事务。"""
    try:
        with access.session.begin_nested():
            access.session.flush()
    except IntegrityError as exc:
        raise Conflict(message) from exc


def csv_param(value: str | None, allowed: tuple[str, ...] | None = None) -> tuple[str, ...] | None:
    if not value:
        return None
    items = tuple(dict.fromkeys(v.strip() for v in value.split(",") if v.strip()))
    if allowed is not None and (bad := [v for v in items if v not in allowed]):
        raise Unprocessable(f"不支持的取值：{', '.join(bad)}")
    return items or None


def platform_names(s: Session) -> dict[str, str]:
    return dict(s.execute(select(PlatformDict.code, PlatformDict.name)).all())


def resolve_window(s: Session, brand_id: int, end: date | None, days: int) -> tuple[date, date, date | None]:
    """默认截止到该品牌最近有数据的一天；还没有数据时截止到今天。"""
    latest = metrics.latest_run_date(s, brand_id)
    if end is None:
        end = latest or biz_date()
    return end - timedelta(days=days - 1), end, latest


TIER_LABELS = {"core": "核心层", "important": "重要层", "longtail": "长尾层", "control": "对照组"}


def tier_param(value: str | None) -> tuple[str, ...]:
    """层级筛选：默认核心 + 重要 + 长尾，对照组不并入客户指标（《技术方案》§9.1）。"""
    return csv_param(value, tuple(TIER_LABELS)) or metrics.CUSTOMER_TIERS
