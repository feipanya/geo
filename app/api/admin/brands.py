"""/api/admin/workspaces/{workspace_id}/brands（《API 接口规范》§4）。

M0 先做列表 / 详情 / 新建，作为第一个走 workspace 作用域的资源，供越权测试遍历；
其余字段与别名、竞品、自有域名在 M1（B-21）补齐。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import WorkspaceAccess, require
from app.core.errors import NotFound
from app.db.models import Brand
from app.services.permissions import Perm

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands", tags=["brands"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanEdit = Annotated[WorkspaceAccess, Depends(require(Perm.EDIT_KNOWLEDGE))]


class BrandIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    domain: str | None = Field(default=None, max_length=200)
    company: str | None = Field(default=None, max_length=200)
    intro: str | None = Field(default=None, max_length=5000)


class BrandOut(BaseModel):
    id: int
    name: str
    domain: str | None
    company: str | None
    intro: str | None
    is_active: bool


class BrandPage(BaseModel):
    items: list[BrandOut]
    total: int
    page: int
    page_size: int


def _out(b: Brand) -> BrandOut:
    return BrandOut(id=b.id, name=b.name, domain=b.domain, company=b.company, intro=b.intro, is_active=b.is_active)


@router.get("")
def list_brands(access: CanView, page: int = 1, page_size: int = 20) -> BrandPage:
    page, page_size = max(page, 1), min(max(page_size, 1), 200)
    base = select(Brand).where(Brand.deleted_at.is_(None))
    total = access.session.scalar(select(func.count()).select_from(base.subquery()))
    rows = access.session.scalars(base.order_by(Brand.id).offset((page - 1) * page_size).limit(page_size))
    return BrandPage(items=[_out(b) for b in rows], total=total or 0, page=page, page_size=page_size)


@router.get("/{brand_id}")
def get_brand(access: CanView, brand_id: int = Path(ge=1)) -> BrandOut:
    brand = access.session.get(Brand, brand_id)  # RLS 之下读不到别的客户的品牌 → 404
    if brand is None or brand.deleted_at is not None:
        raise NotFound()
    return _out(brand)


@router.post("", status_code=201)
def create_brand(body: BrandIn, access: CanEdit) -> BrandOut:
    brand = Brand(workspace_id=access.workspace_id, **body.model_dump())
    access.session.add(brand)
    access.session.flush()
    access.session.refresh(brand)
    return _out(brand)
