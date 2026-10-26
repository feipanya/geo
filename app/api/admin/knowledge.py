"""客户知识库基础（B-21，《API 接口规范》§4）：品牌别名、竞品、自有域名。

域名入库前统一规范化（与信源的 answer_reference.domain 同一套规则），否则三色标记比对不上。
竞品域名、自有域名一变，同一事务里重算该品牌历史信源的三色（B-19，services/monitoring/sources.py）。
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.api.admin.common import brand_or_404, flush_or_conflict
from app.api.deps import WorkspaceAccess, require
from app.core.errors import NotFound, Unprocessable
from app.core.timeutil import utcnow
from app.core.urlnorm import host_of
from app.db.models import BrandAlias, Competitor, CompetitorAlias, OwnedDomain
from app.services.monitoring import sources
from app.services.permissions import Perm

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}", tags=["knowledge"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanEdit = Annotated[WorkspaceAccess, Depends(require(Perm.EDIT_KNOWLEDGE))]
BrandId = Annotated[int, Path(ge=1)]


def _domain(value: str) -> str:
    host = host_of(value if "://" in value else "https://" + value)
    if not host or "." not in host:
        raise Unprocessable(f"不是有效的域名：{value}", code="INVALID_DOMAIN")
    return host


# ---- 品牌别名 → monitorKeywordAliases ------------------------------------------


class AliasIn(BaseModel):
    alias: str = Field(min_length=1, max_length=100)
    is_primary: bool = False


class AliasOut(BaseModel):
    id: int
    alias: str
    is_primary: bool


@router.get("/aliases")
def list_aliases(access: CanView, brand_id: BrandId) -> list[AliasOut]:
    brand_or_404(access, brand_id)
    rows = access.session.scalars(select(BrandAlias).where(BrandAlias.brand_id == brand_id).order_by(BrandAlias.id))
    return [AliasOut(id=r.id, alias=r.alias, is_primary=r.is_primary) for r in rows]


@router.post("/aliases", status_code=201)
def create_alias(body: AliasIn, access: CanEdit, brand_id: BrandId) -> AliasOut:
    brand_or_404(access, brand_id)
    row = BrandAlias(
        workspace_id=access.workspace_id, brand_id=brand_id, alias=body.alias.strip(), is_primary=body.is_primary
    )
    access.session.add(row)
    flush_or_conflict(access, "该别名已存在")
    sources.reclassify_rankings(access.session, brand_id)  # 历史排名里的「本品」标记跟着别名走
    return AliasOut(id=row.id, alias=row.alias, is_primary=row.is_primary)


@router.delete("/aliases/{alias_id}", status_code=204)
def delete_alias(access: CanEdit, brand_id: BrandId, alias_id: int = Path(ge=1)) -> None:
    brand_or_404(access, brand_id)
    n = access.session.execute(
        delete(BrandAlias).where(BrandAlias.id == alias_id, BrandAlias.brand_id == brand_id)
    ).rowcount
    if not n:
        raise NotFound()
    sources.reclassify_rankings(access.session, brand_id)


# ---- 竞品 ------------------------------------------------------------------


class CompetitorIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    intro: str | None = Field(default=None, max_length=2000)
    domains: list[str] = Field(default_factory=list, max_length=20)
    aliases: list[str] = Field(default_factory=list, max_length=20)


class CompetitorPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    intro: str | None = Field(default=None, max_length=2000)
    domains: list[str] | None = Field(default=None, max_length=20)
    aliases: list[str] | None = Field(default=None, max_length=20)


class CompetitorOut(BaseModel):
    id: int
    name: str
    intro: str | None
    domains: list[str]
    aliases: list[str]
    is_auto_found: bool
    is_confirmed: bool


def _competitor_out(access: WorkspaceAccess, c: Competitor) -> CompetitorOut:
    aliases = access.session.scalars(
        select(CompetitorAlias.alias).where(CompetitorAlias.competitor_id == c.id).order_by(CompetitorAlias.id)
    )
    return CompetitorOut(
        id=c.id, name=c.name, intro=c.intro, domains=c.domains or [], aliases=list(aliases),
        is_auto_found=c.is_auto_found, is_confirmed=c.is_confirmed,
    )  # fmt: skip


def _competitor_or_404(access: WorkspaceAccess, brand_id: int, competitor_id: int) -> Competitor:
    c = access.session.get(Competitor, competitor_id)
    if c is None or c.brand_id != brand_id or c.deleted_at is not None:
        raise NotFound()
    return c


def _set_competitor_aliases(access: WorkspaceAccess, competitor_id: int, aliases: list[str]) -> None:
    access.session.execute(delete(CompetitorAlias).where(CompetitorAlias.competitor_id == competitor_id))
    for alias in dict.fromkeys(a.strip() for a in aliases if a.strip()):
        access.session.add(CompetitorAlias(workspace_id=access.workspace_id, competitor_id=competitor_id, alias=alias))


def _reclassify(access: WorkspaceAccess, brand_id: int, *, domains_changed: bool) -> None:
    """竞品域名变了重算信源三色（含排名）；只改了名字或别名时重算排名里的竞品标记就够了。"""
    if domains_changed:
        sources.reclassify(access.session, brand_id)
    else:
        sources.reclassify_rankings(access.session, brand_id)


@router.get("/competitors")
def list_competitors(access: CanView, brand_id: BrandId) -> list[CompetitorOut]:
    brand_or_404(access, brand_id)
    rows = access.session.scalars(
        select(Competitor)
        .where(Competitor.brand_id == brand_id, Competitor.deleted_at.is_(None))
        .order_by(Competitor.id)
    )
    return [_competitor_out(access, c) for c in rows]


@router.post("/competitors", status_code=201)
def create_competitor(body: CompetitorIn, access: CanEdit, brand_id: BrandId) -> CompetitorOut:
    brand_or_404(access, brand_id)
    c = Competitor(
        workspace_id=access.workspace_id, brand_id=brand_id, name=body.name.strip(), intro=body.intro,
        domains=sorted({_domain(d) for d in body.domains}),
    )  # fmt: skip
    access.session.add(c)
    access.session.flush()
    _set_competitor_aliases(access, c.id, body.aliases)
    flush_or_conflict(access, "竞品别名重复")
    _reclassify(access, brand_id, domains_changed=bool(c.domains))
    return _competitor_out(access, c)


@router.patch("/competitors/{competitor_id}")
def update_competitor(
    body: CompetitorPatch, access: CanEdit, brand_id: BrandId, competitor_id: int = Path(ge=1)
) -> CompetitorOut:
    brand_or_404(access, brand_id)
    c = _competitor_or_404(access, brand_id, competitor_id)
    if body.name is not None:
        c.name = body.name.strip()
    if body.intro is not None:
        c.intro = body.intro
    domains_changed = body.domains is not None and sorted({_domain(d) for d in body.domains}) != (c.domains or [])
    if body.domains is not None:
        c.domains = sorted({_domain(d) for d in body.domains})
    if body.aliases is not None:
        _set_competitor_aliases(access, c.id, body.aliases)
    flush_or_conflict(access, "竞品别名重复")
    _reclassify(access, brand_id, domains_changed=domains_changed)
    return _competitor_out(access, c)


@router.delete("/competitors/{competitor_id}", status_code=204)
def delete_competitor(access: CanEdit, brand_id: BrandId, competitor_id: int = Path(ge=1)) -> None:
    brand_or_404(access, brand_id)
    c = _competitor_or_404(access, brand_id, competitor_id)
    c.deleted_at = utcnow()
    access.session.flush()
    _reclassify(access, brand_id, domains_changed=bool(c.domains))


# ---- 自有内容域名清单 ---------------------------------------------------------

PlatformType = Literal["official_site", "wechat_mp", "zhihu", "baijiahao", "bilibili", "toutiao", "other"]


class OwnedDomainIn(BaseModel):
    domain: str = Field(min_length=3, max_length=200, description="域名或任意一个该站点的链接")
    platform_type: PlatformType
    url_prefix: str | None = Field(default=None, max_length=500, description="可选：限定到账号路径")
    account_name: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=500)


class OwnedDomainOut(BaseModel):
    id: int
    domain: str
    platform_type: str
    url_prefix: str | None
    account_name: str | None
    note: str | None


def _domain_out(d: OwnedDomain) -> OwnedDomainOut:
    return OwnedDomainOut(
        id=d.id, domain=d.domain, platform_type=d.platform_type, url_prefix=d.url_prefix,
        account_name=d.account_name, note=d.note,
    )  # fmt: skip


@router.get("/owned-domains")
def list_owned_domains(access: CanView, brand_id: BrandId) -> list[OwnedDomainOut]:
    brand_or_404(access, brand_id)
    rows = access.session.scalars(select(OwnedDomain).where(OwnedDomain.brand_id == brand_id).order_by(OwnedDomain.id))
    return [_domain_out(d) for d in rows]


@router.post("/owned-domains", status_code=201)
def create_owned_domain(body: OwnedDomainIn, access: CanEdit, brand_id: BrandId) -> OwnedDomainOut:
    brand_or_404(access, brand_id)
    d = OwnedDomain(
        workspace_id=access.workspace_id, brand_id=brand_id, domain=_domain(body.domain),
        platform_type=body.platform_type, url_prefix=(body.url_prefix or "").strip() or None,
        account_name=body.account_name, note=body.note,
    )  # fmt: skip
    access.session.add(d)
    access.session.flush()
    sources.reclassify(access.session, brand_id)
    return _domain_out(d)


@router.delete("/owned-domains/{domain_id}", status_code=204)
def delete_owned_domain(access: CanEdit, brand_id: BrandId, domain_id: int = Path(ge=1)) -> None:
    brand_or_404(access, brand_id)
    n = access.session.execute(
        delete(OwnedDomain).where(OwnedDomain.id == domain_id, OwnedDomain.brand_id == brand_id)
    ).rowcount
    if not n:
        raise NotFound()
    sources.reclassify(access.session, brand_id)
