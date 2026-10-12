"""管理端端点共用的小工具。"""

from sqlalchemy.exc import IntegrityError

from app.api.deps import WorkspaceAccess
from app.core.errors import Conflict, NotFound
from app.db.models import Brand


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
