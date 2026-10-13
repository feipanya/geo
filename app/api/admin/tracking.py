"""作品引用追踪（E-11）与外部已发布文章登记（F-18），《API 接口规范》§6。

MVP 阶段文章在系统外发布：登记 URL、发布时间、目标问题后即进入引用追踪。登记后同一事务里
重算该品牌历史信源（B-19），发布前就已经被引用过的记录也能对上。
系统内发布（F-14）上线后由发布流程自动写 article_url，不走这里。
"""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.admin.common import brand_or_404, flush_or_conflict
from app.api.deps import WorkspaceAccess, require
from app.core.errors import NotFound, Unprocessable
from app.core.timeutil import utcnow
from app.core.urlnorm import SHORT_LINK_HOSTS, host_of, normalize_url
from app.db.models import Article, ArticleUrl, Question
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
