"""客户方向分析与核心词（F-02 / F-03，《API 接口规范》§4）。

方向分析与语义扩展都要调用大模型（方向分析还按次付联网搜索费），走异步任务；同一品牌上还在跑的同类任务
不重复创建（409），免得连点两下花两份钱。
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from app.api.admin.common import brand_or_404, flush_or_conflict
from app.api.deps import WorkspaceAccess, require
from app.core.errors import Conflict, NotFound
from app.db.models import DirectionAnalysis, Keyword, Question, QuestionCandidate
from app.llm.schemas.lexicon import Audience, Direction, Evidence, Scenario
from app.services import jobs, lexicon
from app.services.permissions import Perm

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}", tags=["lexicon"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanEdit = Annotated[WorkspaceAccess, Depends(require(Perm.EDIT_KNOWLEDGE))]
BrandId = Annotated[int, Path(ge=1)]
KeywordId = Annotated[int, Path(ge=1)]
Category = Literal["brand_core", "scene_pain", "competitor_compare", "category_industry"]


class LexiconJobOut(BaseModel):
    task_id: str


def _busy(access: WorkspaceAccess, job_type: str, **params: Any) -> None:
    if jobs.active(job_type, access.workspace_id, **params):
        raise Conflict("同一个任务还在进行中，完成后再试", code="JOB_RUNNING")


# ---- 方向分析（F-02） ------------------------------------------------------------------


@router.post("/direction/analyze", status_code=202)
def analyze_direction(access: CanEdit, brand_id: BrandId) -> LexiconJobOut:
    """会产生费用（模型 + 联网搜索，每次最多搜 5 次）。"""
    from app.tasks.content import analyze_direction as task

    brand_or_404(access, brand_id)
    _busy(access, "direction_analyze", brand_id=brand_id)
    job = jobs.create("direction_analyze", workspace_id=access.workspace_id, created_by=access.user.id,
                      params={"brand_id": brand_id})  # fmt: skip
    task.delay(job.id, access.workspace_id, brand_id, access.user.id)
    return LexiconJobOut(task_id=str(job.public_id))


class DirectionVersion(BaseModel):
    id: int
    created_at: datetime
    model: str | None
    search_count: int | None


class DirectionDetail(DirectionVersion):
    prompt_version: str | None
    audiences: list[Audience]
    scenarios: list[Scenario]
    directions: list[Direction]
    evidence: list[Evidence]


class DirectionView(BaseModel):
    analysis: DirectionDetail | None
    versions: list[DirectionVersion]
    existing_keywords: list[str] = Field(description="词库里已有的核心词，前端据此标出「已在词库」")


@router.get("/direction")
def get_direction(
    access: CanView, brand_id: BrandId, analysis_id: Annotated[int | None, Query(ge=1)] = None
) -> DirectionView:  # fmt: skip
    brand_or_404(access, brand_id)
    s = access.session
    rows = list(s.scalars(select(DirectionAnalysis).where(DirectionAnalysis.brand_id == brand_id)
                          .order_by(DirectionAnalysis.id.desc()).limit(20)))  # fmt: skip
    versions = [DirectionVersion(id=r.id, created_at=r.created_at, model=r.model, search_count=r.search_count)
                for r in rows]  # fmt: skip
    pick = next((r for r in rows if r.id == analysis_id), None) if analysis_id else (rows[0] if rows else None)
    if analysis_id and pick is None:
        pick = s.get(DirectionAnalysis, analysis_id)
        if pick is None or pick.brand_id != brand_id:
            raise NotFound()
    detail = None
    if pick is not None:
        detail = DirectionDetail(
            id=pick.id, created_at=pick.created_at, model=pick.model, search_count=pick.search_count,
            prompt_version=pick.prompt_version, audiences=pick.audiences or [], scenarios=pick.scenarios or [],
            directions=pick.directions or [], evidence=pick.evidence or [],
        )  # fmt: skip
    existing = list(s.scalars(select(Keyword.term).where(Keyword.brand_id == brand_id)))
    return DirectionView(analysis=detail, versions=versions, existing_keywords=existing)


class TermIn(BaseModel):
    term: str = Field(min_length=1, max_length=50)
    category: Category | None = None


class ToKeywordsIn(BaseModel):
    keywords: list[TermIn] = Field(min_length=1, max_length=100)


class ToKeywordsOut(BaseModel):
    created: list[str]
    skipped: list[str] = Field(description="词库里已有，跳过（不改原分类）")


@router.post("/direction/to-keywords")
def direction_to_keywords(body: ToKeywordsIn, access: CanEdit, brand_id: BrandId) -> ToKeywordsOut:
    brand_or_404(access, brand_id)
    r = lexicon.add_keywords(access.session, access.workspace_id, brand_id,
                             [(k.term, k.category) for k in body.keywords])  # fmt: skip
    return ToKeywordsOut(created=r.created, skipped=r.skipped)


# ---- 核心词 ------------------------------------------------------------------------


class KeywordOut(BaseModel):
    id: int
    term: str
    category: str | None
    heat: int | None
    is_brand_word: bool
    question_count: int = Field(description="挂在这个词下的正式问题数（衍生问题数）")
    pending_candidates: int = Field(description="扩展出来、还没处理的候选数")
    created_at: datetime


@router.get("/keywords")
def list_keywords(access: CanView, brand_id: BrandId) -> list[KeywordOut]:
    brand_or_404(access, brand_id)
    s = access.session
    q_count = dict(s.execute(
        select(Question.keyword_id, func.count()).where(Question.brand_id == brand_id, Question.deleted_at.is_(None),
                                                        Question.keyword_id.is_not(None))
        .group_by(Question.keyword_id)).all())  # fmt: skip
    c_count = dict(s.execute(
        select(QuestionCandidate.keyword_id, func.count())
        .where(QuestionCandidate.brand_id == brand_id, QuestionCandidate.status == "pending",
               QuestionCandidate.keyword_id.is_not(None))
        .group_by(QuestionCandidate.keyword_id)).all())  # fmt: skip
    rows = s.scalars(select(Keyword).where(Keyword.brand_id == brand_id)
                     .order_by(Keyword.heat.desc().nulls_last(), Keyword.id))  # fmt: skip
    return [KeywordOut(id=k.id, term=k.term, category=k.category, heat=k.heat, is_brand_word=k.is_brand_word,
                       question_count=q_count.get(k.id, 0), pending_candidates=c_count.get(k.id, 0),
                       created_at=k.created_at) for k in rows]  # fmt: skip


class KeywordIn(BaseModel):
    term: str = Field(min_length=1, max_length=50)
    category: Category | None = None
    heat: int | None = Field(default=None, ge=0, le=1_000_000)
    is_brand_word: bool = False


class KeywordPatch(BaseModel):
    category: Category | None = None
    heat: int | None = Field(default=None, ge=0, le=1_000_000)
    is_brand_word: bool | None = None


def _keyword_out(k: Keyword) -> KeywordOut:
    return KeywordOut(id=k.id, term=k.term, category=k.category, heat=k.heat, is_brand_word=k.is_brand_word,
                      question_count=0, pending_candidates=0, created_at=k.created_at)  # fmt: skip


@router.post("/keywords", status_code=201)
def create_keyword(body: KeywordIn, access: CanEdit, brand_id: BrandId) -> KeywordOut:
    brand_or_404(access, brand_id)
    k = Keyword(workspace_id=access.workspace_id, brand_id=brand_id, term=body.term.strip(), category=body.category,
                heat=body.heat, is_brand_word=body.is_brand_word)  # fmt: skip
    access.session.add(k)
    flush_or_conflict(access, "词库里已有这个核心词")
    access.session.refresh(k)
    return _keyword_out(k)


def _keyword_or_404(access: WorkspaceAccess, brand_id: int, keyword_id: int) -> Keyword:
    k = access.session.get(Keyword, keyword_id)
    if k is None or k.brand_id != brand_id:
        raise NotFound()
    return k


@router.patch("/keywords/{keyword_id}")
def update_keyword(body: KeywordPatch, access: CanEdit, brand_id: BrandId, keyword_id: KeywordId) -> KeywordOut:
    brand_or_404(access, brand_id)
    k = _keyword_or_404(access, brand_id, keyword_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(k, key, value)
    access.session.flush()
    return _keyword_out(k)


@router.delete("/keywords/{keyword_id}", status_code=204)
def delete_keyword(access: CanEdit, brand_id: BrandId, keyword_id: KeywordId) -> None:
    """问题与候选上的关联随外键置空，问题本身不删。"""
    brand_or_404(access, brand_id)
    _keyword_or_404(access, brand_id, keyword_id)
    access.session.execute(delete(Keyword).where(Keyword.id == keyword_id))


class ExpandIn(BaseModel):
    count: int = Field(default=10, ge=3, le=30)


@router.post("/keywords/{keyword_id}/expand", status_code=202)
def expand_keyword(body: ExpandIn, access: CanEdit, brand_id: BrandId, keyword_id: KeywordId) -> LexiconJobOut:
    """会产生费用。结果进候选池（origin='expand'），入池前与已有问题、候选、同批之间去重。"""
    from app.tasks.content import expand_keyword as task

    brand_or_404(access, brand_id)
    _keyword_or_404(access, brand_id, keyword_id)
    _busy(access, "keyword_expand", keyword_id=keyword_id)
    job = jobs.create("keyword_expand", workspace_id=access.workspace_id, created_by=access.user.id,
                      params={"brand_id": brand_id, "keyword_id": keyword_id, "count": body.count})  # fmt: skip
    task.delay(job.id, access.workspace_id, brand_id, keyword_id, body.count)
    return LexiconJobOut(task_id=str(job.public_id))
