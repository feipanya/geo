"""知识库文档与品牌口径（F-01，《API 接口规范》§4）。

- 文档：上传（txt / md / docx / pdf）、链接、手填三种来源；只存抽取出的文本。建好后派发入库任务（切分、嵌入），
  返回 task_id 供前端轮询
- 上传处提示「只收录网上可公开获取的资料」：这是大模型路由不受境内外限制的前提（2026-10-10 决策）
- 品牌口径与禁用语：文章生成与审核前检测都读它，整体覆盖保存
"""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Path, Query, Request, UploadFile
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import delete, select

from app.api.admin.common import brand_or_404
from app.api.deps import WorkspaceAccess, client_meta, require
from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.timeutil import utcnow
from app.db.models import BrandGuideline, KbChunk, KbDocument
from app.llm import gateway
from app.services import audit, jobs
from app.services.knowledge import documents, extract, retrieval
from app.services.permissions import Perm

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}", tags=["knowledge"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanEdit = Annotated[WorkspaceAccess, Depends(require(Perm.EDIT_KNOWLEDGE))]
BrandId = Annotated[int, Path(ge=1)]
DocumentId = Annotated[int, Path(ge=1)]
LIST_MAX = 100


# ---- 品牌口径与禁用语 -------------------------------------------------------------


def _clean_list(values: list[str]) -> list[str]:
    out = list(dict.fromkeys(v.strip() for v in values if v and v.strip()))
    if len(out) > LIST_MAX:
        raise ValueError(f"最多 {LIST_MAX} 条")
    if too_long := [v for v in out if len(v) > 100]:
        raise ValueError(f"每条最多 100 字：{too_long[0][:20]}…")
    return out


class GuidelineIn(BaseModel):
    tone: str | None = Field(default=None, max_length=2000, description="怎么称呼、什么语气、必须带的资质声明")
    must_include: list[str] = Field(default_factory=list, description="文章里必须出现的说法")
    forbidden_words: list[str] = Field(default_factory=list, description="禁用表述：生成时禁止、检测时标红")

    @field_validator("must_include", "forbidden_words")
    @classmethod
    def _lists(cls, v: list[str]) -> list[str]:
        return _clean_list(v)

    @model_validator(mode="after")
    def _no_overlap(self) -> "GuidelineIn":
        if both := set(self.must_include) & set(self.forbidden_words):
            raise ValueError(f"同一说法不能既必须包含又禁用：{'、'.join(sorted(both))}")
        return self


class GuidelineOut(BaseModel):
    tone: str | None
    must_include: list[str]
    forbidden_words: list[str]
    updated_at: datetime | None


@router.get("/guideline")
def get_guideline(access: CanView, brand_id: BrandId) -> GuidelineOut:
    brand_or_404(access, brand_id)
    row = access.session.scalar(select(BrandGuideline).where(BrandGuideline.brand_id == brand_id))
    if row is None:
        return GuidelineOut(tone=None, must_include=[], forbidden_words=[], updated_at=None)
    return GuidelineOut(tone=row.tone, must_include=row.must_include or [], forbidden_words=row.forbidden_words or [],
                        updated_at=row.updated_at)  # fmt: skip


@router.put("/guideline")
def put_guideline(body: GuidelineIn, request: Request, access: CanEdit, brand_id: BrandId) -> GuidelineOut:
    brand_or_404(access, brand_id)
    row = access.session.scalar(select(BrandGuideline).where(BrandGuideline.brand_id == brand_id))
    if row is None:
        row = BrandGuideline(workspace_id=access.workspace_id, brand_id=brand_id)
        access.session.add(row)
    row.tone = (body.tone or "").strip() or None
    row.must_include, row.forbidden_words, row.updated_at = body.must_include, body.forbidden_words, utcnow()
    access.session.flush()
    ip, ua = client_meta(request)
    audit.record(
        audit.Action.CONFIG_CHANGE, access.user.actor(ip, ua), workspace_id=access.workspace_id,
        object_type="brand_guideline", object_id=brand_id,
        detail={"must_include": len(body.must_include), "forbidden_words": len(body.forbidden_words)},
    )  # fmt: skip
    return GuidelineOut(tone=row.tone, must_include=row.must_include, forbidden_words=row.forbidden_words,
                        updated_at=row.updated_at)  # fmt: skip


# ---- 知识库文档 ----------------------------------------------------------------


class KbDocumentOut(BaseModel):
    id: int
    title: str
    source_type: str | None
    url: str | None
    status: str  # pending / processing / ready / failed
    chunk_count: int
    chars: int
    error: str | None = Field(description="失败原因，或成功时的提示（截断、向量化失败暂按关键词检索）")
    created_at: datetime
    updated_at: datetime


class KbSearchStatus(BaseModel):
    mode: Literal["vector", "keyword", "empty"]
    embedding_model: str | None = Field(description="当前生效的 embedding 模型；null = 没配，按关键词检索")
    chunks: int
    embedded_chunks: int


class KbDocumentList(BaseModel):
    items: list[KbDocumentOut]
    search: KbSearchStatus
    allowed_extensions: list[str]
    max_upload_mb: int


class KbDocumentCreated(BaseModel):
    document: KbDocumentOut
    task_id: str


def _out(d: KbDocument) -> KbDocumentOut:
    return KbDocumentOut(id=d.id, title=d.title, source_type=d.source_type, url=d.url, status=d.status,
                       chunk_count=d.chunk_count, chars=len(d.content or ""), error=d.error, created_at=d.created_at,
                       updated_at=d.updated_at)  # fmt: skip


def _status(access: WorkspaceAccess, brand_id: int) -> KbSearchStatus:
    cov = retrieval.coverage(access.session, brand_id)
    mode = "empty" if cov.total == 0 else "vector" if cov.vector_ready else "keyword"
    return KbSearchStatus(mode=mode, embedding_model=cov.model_id, chunks=cov.total, embedded_chunks=cov.embedded)


@router.get("/kb-documents")
def list_documents(access: CanView, brand_id: BrandId) -> KbDocumentList:
    brand_or_404(access, brand_id)
    rows = access.session.scalars(
        select(KbDocument).where(KbDocument.brand_id == brand_id).order_by(KbDocument.created_at.desc())
    )
    return KbDocumentList(items=[_out(d) for d in rows], search=_status(access, brand_id),
                        allowed_extensions=list(extract.EXTENSIONS),
                        max_upload_mb=extract.MAX_UPLOAD_BYTES // 1024 // 1024)  # fmt: skip


def _start(access: WorkspaceAccess, doc: KbDocument) -> str:
    from app.tasks.content import ingest_document

    job = jobs.create("kb_ingest", workspace_id=access.workspace_id, created_by=access.user.id,
                      params={"document_id": doc.id})  # fmt: skip
    ingest_document.delay(job.id, access.workspace_id, doc.id)
    return str(job.public_id)


def _created(access: WorkspaceAccess, doc: KbDocument) -> KbDocumentCreated:
    task_id = _start(access, doc)
    fresh = access.session.get(KbDocument, doc.id)  # 测试环境任务同步执行，这里能看到入库后的状态
    if fresh is not None:
        access.session.refresh(fresh)
    return KbDocumentCreated(document=_out(fresh or doc), task_id=task_id)


def _create(access: WorkspaceAccess, brand_id: int, **kwargs) -> KbDocument:
    try:
        return documents.create(access.workspace_id, brand_id, created_by=access.user.id, **kwargs)
    except documents.DuplicateDocument as exc:
        raise Conflict(str(exc), code="DUPLICATE_DOCUMENT", detail={"document_id": exc.document_id}) from exc
    except extract.ExtractError as exc:
        raise Unprocessable(str(exc), code="EXTRACT_FAILED") from exc


class KbDocumentIn(BaseModel):
    source_type: Literal["url", "manual"]
    title: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=2000)
    content: str | None = Field(default=None, max_length=extract.MAX_CHARS)

    @model_validator(mode="after")
    def _by_type(self) -> "KbDocumentIn":
        if self.source_type == "url" and not (self.url or "").strip():
            raise ValueError("链接来源必须填 url")
        if self.source_type == "manual" and not ((self.content or "").strip() and (self.title or "").strip()):
            raise ValueError("手填资料必须有标题和正文")
        return self


@router.post("/kb-documents", status_code=201)
def create_document(body: KbDocumentIn, access: CanEdit, brand_id: BrandId) -> KbDocumentCreated:
    brand_or_404(access, brand_id)
    if body.source_type == "url":
        url = (body.url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise Unprocessable("链接要以 http:// 或 https:// 开头", code="INVALID_URL")
        doc = _create(access, brand_id, source_type="url", title=(body.title or "").strip() or url, url=url)
    else:
        doc = _create(access, brand_id, source_type="manual", title=(body.title or "").strip(), content=body.content)
    return _created(access, doc)


@router.post("/kb-documents/upload", status_code=201)
def upload_document(
    access: CanEdit, brand_id: BrandId, file: Annotated[UploadFile, File(description="txt / md / docx / pdf")],
    title: Annotated[str | None, Form(max_length=200)] = None,
) -> KbDocumentCreated:  # fmt: skip
    brand_or_404(access, brand_id)
    data = file.file.read(extract.MAX_UPLOAD_BYTES + 1)
    name = file.filename or "upload.txt"
    try:
        content = extract.extract_file(name, data)
    except extract.ExtractError as exc:
        raise Unprocessable(str(exc), code="EXTRACT_FAILED") from exc
    doc = _create(access, brand_id, source_type="upload", title=(title or "").strip() or extract.guess_title(name),
                  content=content)  # fmt: skip
    return _created(access, doc)


def _doc_or_404(access: WorkspaceAccess, brand_id: int, document_id: int) -> KbDocument:
    doc = access.session.get(KbDocument, document_id)
    if doc is None or doc.brand_id != brand_id:
        raise NotFound()
    return doc


class KbChunkOut(BaseModel):
    index: int
    heading: str | None
    content: str
    token_count: int | None
    embedded: bool = Field(description="是否已有当前模型的向量")


class KbDocumentDetail(KbDocumentOut):
    content: str | None
    chunks: list[KbChunkOut]


@router.get("/kb-documents/{document_id}")
def get_document(access: CanView, brand_id: BrandId, document_id: DocumentId) -> KbDocumentDetail:
    brand_or_404(access, brand_id)
    doc = _doc_or_404(access, brand_id, document_id)
    model_id = gateway.embedding_model_id()
    chunks = access.session.scalars(
        select(KbChunk).where(KbChunk.document_id == document_id).order_by(KbChunk.chunk_index)
    )
    return KbDocumentDetail(
        **_out(doc).model_dump(), content=doc.content,
        chunks=[KbChunkOut(index=c.chunk_index, heading=c.heading, content=c.content, token_count=c.token_count,
                         embedded=model_id is not None and c.embedding_model == model_id) for c in chunks],
    )  # fmt: skip


@router.delete("/kb-documents/{document_id}", status_code=204)
def delete_document(request: Request, access: CanEdit, brand_id: BrandId, document_id: DocumentId) -> None:
    brand_or_404(access, brand_id)
    doc = _doc_or_404(access, brand_id, document_id)
    title = doc.title
    access.session.execute(delete(KbDocument).where(KbDocument.id == document_id))  # 切块随外键级联删除
    ip, ua = client_meta(request)
    audit.record(audit.Action.DELETE, access.user.actor(ip, ua), workspace_id=access.workspace_id,
                 object_type="kb_document", object_id=document_id, detail={"title": title})  # fmt: skip


class KbTaskOut(BaseModel):
    task_id: str


@router.post("/kb-documents/{document_id}/reprocess", status_code=202)
def reprocess_document(access: CanEdit, brand_id: BrandId, document_id: DocumentId) -> KbTaskOut:
    brand_or_404(access, brand_id)
    doc = _doc_or_404(access, brand_id, document_id)
    if not documents.can_reprocess(doc):
        raise Conflict("这份文档正在处理中", code="DOCUMENT_BUSY")
    documents.mark_pending(access.workspace_id, document_id)
    return KbTaskOut(task_id=_start(access, doc))


class KbHitOut(BaseModel):
    chunk_id: int
    document_id: int
    title: str
    heading: str | None
    content: str
    score: float


class KbSearchOut(BaseModel):
    mode: Literal["vector", "keyword", "empty"]
    note: str | None
    hits: list[KbHitOut]


@router.get("/kb-search")
def search(
    access: CanView, brand_id: BrandId, q: Annotated[str, Query(max_length=500)] = "",
    keywords: Annotated[str | None, Query(max_length=500, description="目标词，逗号分隔")] = None,
    k: Annotated[int, Query(ge=1, le=20)] = retrieval.TOP_K,
) -> KbSearchOut:  # fmt: skip
    """与文章生成同一套检索，用来检查知识库能不能被找到。"""
    brand_or_404(access, brand_id)  # 先确认品牌可见，再校验参数：别人的品牌一律 404
    if not q.strip():
        raise Unprocessable("请输入要检索的问题", code="EMPTY_QUERY")
    kws = [w.strip() for w in (keywords or "").replace("，", ",").split(",") if w.strip()]
    result = retrieval.search(access.session, brand_id, q, keywords=kws, k=k, workspace_id=access.workspace_id)
    return KbSearchOut(mode=result.mode, note=result.note, hits=[KbHitOut(**h.__dict__) for h in result.hits])
