"""文章（F-05 – F-07，《API 接口规范》§6）：生成、编辑与留痕、配图、导出。

- 读：运营（GENERATE_ARTICLE）与审核员（REVIEW_ARTICLE）都能看；客户角色看不到未发布的稿子
- 生成走异步任务；同一篇文章还在生成时不重复创建（409）
- 编辑：草稿与被打回的稿子由运营改；每次保存一条修改留痕（快照 + 按字计的增删量）
- 配图：模型在正文里标出配图位，人工上传；图片经鉴权接口读取（前端转 data URL，开发与生产同一条路径）
- 导出：Word 下载（已上传的配图嵌进去）；Markdown / 纯文本 / 公众号 HTML 返回文本供一键复制
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Path, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.admin.common import brand_or_404
from app.api.deps import WorkspaceAccess, require
from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.storage import get_storage
from app.core.timeutil import utcnow
from app.db.models import AppUser, Article, ArticleRevision, Question
from app.services import jobs
from app.services.articles import generation, markdown
from app.services.permissions import Perm, allowed

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}/articles", tags=["articles"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanWrite = Annotated[WorkspaceAccess, Depends(require(Perm.GENERATE_ARTICLE))]
BrandId = Annotated[int, Path(ge=1)]
ArticleId = Annotated[int, Path(ge=1)]
Platform = Literal["wechat_mp", "zhihu", "baijiahao", "toutiao", "official_site", "bilibili", "other"]
EDITABLE = ("draft", "rejected")
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_TYPES = {b"\xff\xd8\xff": ("jpg", "image/jpeg"), b"\x89PNG": ("png", "image/png")}


def _reader(access: CanView) -> WorkspaceAccess:
    """未发布的稿子只给内部人员看：能写稿的运营与审核员。"""
    roles = set(access.roles)
    if not (allowed(roles, Perm.GENERATE_ARTICLE) or allowed(roles, Perm.REVIEW_ARTICLE)):
        raise Forbidden()
    return access


CanRead = Annotated[WorkspaceAccess, Depends(_reader)]


def _article_or_404(access: WorkspaceAccess, brand_id: int, article_id: int) -> Article:
    a = access.session.get(Article, article_id)
    if a is None or a.brand_id != brand_id or a.deleted_at is not None:
        raise NotFound()
    return a


# ---- 生成（F-05） ------------------------------------------------------------------------


class GenerateIn(BaseModel):
    article_id: int | None = Field(default=None, ge=1, description="在已有的内容任务 / 草稿上生成；不传则新建一篇")
    question_id: int | None = Field(default=None, ge=1, description="新建时的目标问题")
    keywords: list[str] = Field(default_factory=list, max_length=12, description="额外的目标词")
    platform: Platform | None = None
    word_count: int | None = Field(default=None, ge=300, le=5000)
    target_message: str | None = Field(default=None, max_length=500, description="本次要覆盖的认知")


class GenerateOut(BaseModel):
    article_id: int
    task_id: str


@router.post("/generate", status_code=202)
def generate_article(body: GenerateIn, access: CanWrite, brand_id: BrandId) -> GenerateOut:
    """会产生费用。上下文（检索词、知识库、口径、诊断结论）由服务端组装。"""
    from app.tasks.content import generate_article as task

    brand_or_404(access, brand_id)
    s = access.session
    if body.article_id:
        a = _article_or_404(access, brand_id, body.article_id)
        if a.status not in EDITABLE:
            raise Conflict("只有草稿和被打回的文章能生成", code="NOT_EDITABLE")
        if jobs.active("article_generate", access.workspace_id, article_id=a.id):
            raise Conflict("这篇文章正在生成", code="JOB_RUNNING")
    else:
        question = None
        if body.question_id:
            question = s.get(Question, body.question_id)
            if question is None or question.brand_id != brand_id or question.deleted_at is not None:
                raise NotFound()
        if question is None and not body.keywords:
            raise Unprocessable("手动新建要给目标问题或目标词", code="NO_TARGET")
        a = generation.create_manual(
            access.workspace_id, brand_id, question_id=question.id if question else None,
            title=question.text if question else "、".join(body.keywords), keywords=body.keywords,
            platform=body.platform, word_count=body.word_count, user_id=access.user.id,
        )  # fmt: skip
    params: dict[str, Any] = body.model_dump(exclude={"article_id", "question_id"}, exclude_none=True)
    job = jobs.create("article_generate", workspace_id=access.workspace_id, created_by=access.user.id,
                      params={"article_id": a.id, **params})  # fmt: skip
    task.delay(job.id, access.workspace_id, a.id, params, access.user.id)
    return GenerateOut(article_id=a.id, task_id=str(job.public_id))


# ---- 列表与详情 ----------------------------------------------------------------------------


class ArticleItem(BaseModel):
    id: int
    title: str
    status: str
    source_type: str | None
    target_platform: str | None
    target_question: str | None
    chars: int = Field(description="正文字数（不计标记与空白）")
    prompt_version: str | None
    model: str | None
    ai_score: float | None
    updated_at: datetime


@router.get("")
def list_articles(
    access: CanRead, brand_id: BrandId,
    status: Annotated[str | None, Query(description="逗号分隔，如 draft,rejected")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[ArticleItem]:  # fmt: skip
    """有正文的文章（没生成过的内容任务在「内容任务」里）。按效果排序随 F-16 上线。"""
    brand_or_404(access, brand_id)
    s = access.session
    q = select(Article).where(Article.brand_id == brand_id, Article.deleted_at.is_(None), Article.body.is_not(None),
                              Article.body != "")  # fmt: skip
    if status:
        q = q.where(Article.status.in_([x.strip() for x in status.split(",") if x.strip()]))
    rows = list(s.scalars(q.order_by(Article.updated_at.desc(), Article.id.desc()).limit(limit)))
    qids = {a.target_question_id for a in rows if a.target_question_id}
    texts = dict(s.execute(select(Question.id, Question.text).where(Question.id.in_(qids))).all()) if qids else {}
    return [ArticleItem(
        id=a.id, title=a.title, status=a.status, source_type=a.source_type, target_platform=a.target_platform,
        target_question=texts.get(a.target_question_id), chars=markdown.char_count(a.body or ""),
        prompt_version=a.prompt_version, model=a.model, ai_score=float(a.ai_score) if a.ai_score is not None else None,
        updated_at=a.updated_at,
    ) for a in rows]  # fmt: skip


class ImageOut(BaseModel):
    slot: int
    description: str
    uploaded: bool


class ArticleDetail(BaseModel):
    id: int
    title: str
    body: str | None
    status: str
    source_type: str | None
    source_ref: dict[str, Any]
    target_question_id: int | None
    target_question: str | None
    target_keywords: list[str]
    target_platform: str | None
    word_count: int | None
    chars: int
    alt_titles: list[str]
    images: list[ImageOut]
    rag_refs: list[dict[str, Any]]
    prompt_version: str | None
    model: str | None
    revisions: int
    generating: str | None = Field(description="正在生成时给出任务 task_id，前端据此轮询")
    editable: bool
    created_at: datetime
    updated_at: datetime


def _detail(access: WorkspaceAccess, a: Article) -> ArticleDetail:
    s = access.session
    qtext = s.scalar(select(Question.text).where(Question.id == a.target_question_id)) if a.target_question_id else None
    revisions = s.scalar(select(func.count()).select_from(ArticleRevision).where(ArticleRevision.article_id == a.id))
    job = jobs.active("article_generate", access.workspace_id, article_id=a.id)
    return ArticleDetail(
        id=a.id, title=a.title, body=a.body, status=a.status, source_type=a.source_type, source_ref=a.source_ref or {},
        target_question_id=a.target_question_id, target_question=qtext, target_keywords=a.target_keywords or [],
        target_platform=a.target_platform, word_count=a.word_count, chars=markdown.char_count(a.body or ""),
        alt_titles=a.alt_titles or [],
        images=[ImageOut(slot=i["slot"], description=i.get("description", ""), uploaded=bool(i.get("oss_key")))
                for i in a.images or []],
        rag_refs=a.rag_refs or [], prompt_version=a.prompt_version, model=a.model, revisions=revisions or 0,
        generating=str(job.public_id) if job else None, editable=a.status in EDITABLE,
        created_at=a.created_at, updated_at=a.updated_at,
    )  # fmt: skip


@router.get("/{article_id}")
def get_article(access: CanRead, brand_id: BrandId, article_id: ArticleId) -> ArticleDetail:
    brand_or_404(access, brand_id)
    return _detail(access, _article_or_404(access, brand_id, article_id))


# ---- 编辑与留痕（F-11） ----------------------------------------------------------------------


class ArticlePatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    body: str | None = Field(default=None, max_length=50_000)
    alt_titles: list[str] | None = Field(default=None, max_length=10)
    target_platform: Platform | None = None
    note: str | None = Field(default=None, max_length=200, description="这次改了什么（可选），记在留痕里")


@router.patch("/{article_id}")
def update_article(body: ArticlePatch, access: CanWrite, brand_id: BrandId, article_id: ArticleId) -> ArticleDetail:
    brand_or_404(access, brand_id)
    a = _article_or_404(access, brand_id, article_id)
    if a.status not in EDITABLE:
        raise Conflict("已提交审核或已排期的文章不能直接改", code="NOT_EDITABLE")
    if jobs.active("article_generate", access.workspace_id, article_id=a.id):
        raise Conflict("这篇文章正在生成，生成完再改", code="JOB_RUNNING")
    data = body.model_dump(exclude_unset=True)
    previous = generation.snapshot_of(a)
    if "title" in data:
        a.title = data["title"].strip()
    if "body" in data:
        a.body = (data["body"] or "").strip()
    if "alt_titles" in data:
        a.alt_titles = [t.strip() for t in data["alt_titles"] or [] if t.strip()]
    if "target_platform" in data:
        a.target_platform = data["target_platform"]
    if generation.snapshot_of(a) != previous:
        generation.add_revision(access.session, a, kind="edit", user_id=access.user.id, previous=previous,
                                note=data.get("note"))  # fmt: skip
        a.checked_hash = None  # 改过稿就得重新检测（F-08）
    a.updated_at = utcnow()
    access.session.flush()
    return _detail(access, a)


@router.delete("/{article_id}", status_code=204)
def delete_article(access: CanWrite, brand_id: BrandId, article_id: ArticleId) -> None:
    brand_or_404(access, brand_id)
    a = _article_or_404(access, brand_id, article_id)
    if a.status not in EDITABLE:
        raise Conflict("已提交审核、排期或发布的文章不能删除", code="NOT_EDITABLE")
    a.deleted_at = a.updated_at = utcnow()


class RevisionOut(BaseModel):
    id: int
    revision_no: int
    kind: str
    chars_added: int
    chars_removed: int
    editor: str | None
    note: str | None
    created_at: datetime
    diff: str | None = None
    snapshot: str | None = None


@router.get("/{article_id}/revisions")
def list_revisions(
    access: CanRead, brand_id: BrandId, article_id: ArticleId,
    revision_id: Annotated[int | None, Query(ge=1, description="给出时只返回这一条，带快照与 diff")] = None,
) -> list[RevisionOut]:  # fmt: skip
    brand_or_404(access, brand_id)
    _article_or_404(access, brand_id, article_id)
    q = (select(ArticleRevision, AppUser.email).outerjoin(AppUser, AppUser.id == ArticleRevision.edited_by)
         .where(ArticleRevision.article_id == article_id))  # fmt: skip
    if revision_id:
        q = q.where(ArticleRevision.id == revision_id)
    rows = access.session.execute(q.order_by(ArticleRevision.revision_no.desc())).all()
    if revision_id and not rows:
        raise NotFound()
    return [RevisionOut(
        id=r.id, revision_no=r.revision_no, kind=r.kind, chars_added=r.chars_added, chars_removed=r.chars_removed,
        editor=email, note=r.note, created_at=r.created_at,
        diff=r.diff if revision_id else None, snapshot=r.snapshot if revision_id else None,
    ) for r, email in rows]  # fmt: skip


# ---- 配图（F-06） ---------------------------------------------------------------------------


def _image_kind(data: bytes) -> tuple[str, str]:
    for magic, kind in IMAGE_TYPES.items():
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    raise Unprocessable("只支持 jpg、png、webp 图片", code="BAD_IMAGE")


def _slot(a: Article, slot: int) -> dict[str, Any]:
    item = next((i for i in a.images or [] if i.get("slot") == slot), None)
    if item is None:
        raise NotFound()
    return item


@router.post("/{article_id}/images/{slot}")
def upload_image(
    access: CanWrite, brand_id: BrandId, article_id: ArticleId, slot: Annotated[int, Path(ge=1, le=10)],
    file: Annotated[UploadFile, File(description="jpg / png / webp，不超过 5 MB")],
) -> ArticleDetail:  # fmt: skip
    brand_or_404(access, brand_id)
    a = _article_or_404(access, brand_id, article_id)
    if a.status not in EDITABLE:
        raise Conflict("已提交审核或已排期的文章不能改配图", code="NOT_EDITABLE")
    _slot(a, slot)
    data = file.file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise Unprocessable("图片超过 5 MB", code="IMAGE_TOO_LARGE")
    ext, content_type = _image_kind(data)
    key = f"articles/{access.workspace_id}/{a.id}/{slot}-{uuid.uuid4().hex[:12]}.{ext}"
    get_storage().put(key, data, content_type)
    a.images = [{**i, "oss_key": key, "content_type": content_type} if i.get("slot") == slot else i
                for i in a.images or []]  # fmt: skip
    a.updated_at = utcnow()
    access.session.flush()
    return _detail(access, a)


@router.delete("/{article_id}/images/{slot}")
def remove_image(
    access: CanWrite, brand_id: BrandId, article_id: ArticleId, slot: Annotated[int, Path(ge=1, le=10)]
) -> ArticleDetail:  # fmt: skip
    brand_or_404(access, brand_id)
    a = _article_or_404(access, brand_id, article_id)
    if a.status not in EDITABLE:
        raise Conflict("已提交审核或已排期的文章不能改配图", code="NOT_EDITABLE")
    _slot(a, slot)
    a.images = [{**i, "oss_key": None} if i.get("slot") == slot else i for i in a.images or []]
    a.updated_at = utcnow()
    access.session.flush()
    return _detail(access, a)


@router.get("/{article_id}/images/{slot}", response_class=Response)
def read_image(
    access: CanRead, brand_id: BrandId, article_id: ArticleId, slot: Annotated[int, Path(ge=1, le=10)]
) -> Response:  # fmt: skip
    """图片内容（鉴权后读取）：不用签名链接，开发环境的本地存储没有可访问的地址。"""
    brand_or_404(access, brand_id)
    item = _slot(_article_or_404(access, brand_id, article_id), slot)
    if not item.get("oss_key"):
        raise NotFound()
    data = get_storage().read(item["oss_key"])
    return Response(
        data, media_type=item.get("content_type") or "image/jpeg", headers={"Cache-Control": "private, no-store"}
    )


# ---- 导出（F-07） ---------------------------------------------------------------------------


class ExportOut(BaseModel):
    format: str
    content: str


@router.get("/{article_id}/export", response_model=ExportOut)
def export_article(
    access: CanRead, brand_id: BrandId, article_id: ArticleId,
    format: Literal["docx", "markdown", "text", "wechat"] = "docx",
) -> Response | ExportOut:  # fmt: skip
    """docx 直接下载（文件名只用 ASCII，部分环境下中文文件名会被换成 download）；其余返回文本供复制。"""
    brand_or_404(access, brand_id)
    a = _article_or_404(access, brand_id, article_id)
    if not a.body:
        raise Conflict("文章还没有正文", code="EMPTY")
    if format == "markdown":
        return ExportOut(format=format, content=markdown.to_markdown(a.title, a.body))
    if format == "text":
        return ExportOut(format=format, content=markdown.to_text(a.title, a.body))
    if format == "wechat":
        return ExportOut(format=format, content=markdown.to_wechat_html(a.title, a.body))
    storage = get_storage()
    images = {i["slot"]: storage.read(i["oss_key"]) for i in a.images or [] if i.get("oss_key")}
    data = markdown.to_docx(a.title, a.body, images)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="geo-article-{a.id}.docx"'})  # fmt: skip
