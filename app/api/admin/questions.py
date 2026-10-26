"""问题管理（B-22，《API 接口规范》§4）：问题 CRUD、CSV 批量导入、批量改 tier。

tier 是成本控制的抓手；对照组（control）的问题不投放内容，作为效果归因的基线（§10）。
"""

import csv
import io
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from app.api.admin.common import brand_or_404
from app.api.deps import WorkspaceAccess, require
from app.core.errors import NotFound, Unprocessable
from app.core.timeutil import utcnow
from app.db.models import Question
from app.services import lexicon
from app.services.permissions import Perm

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}/questions", tags=["questions"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanEdit = Annotated[WorkspaceAccess, Depends(require(Perm.EDIT_KNOWLEDGE))]
BrandId = Annotated[int, Path(ge=1)]
Tier = Literal["core", "important", "longtail", "control"]
MAX_IMPORT_ROWS = 2000


Category = Literal["brand_core", "scene_pain", "competitor_compare", "category_industry"]


class QuestionIn(BaseModel):
    text: str = Field(min_length=2, max_length=500)
    tier: Tier = "longtail"
    category: Category | None = None
    use_reasoning: bool = False
    region_code: str | None = Field(default=None, max_length=20)


class QuestionPatch(BaseModel):
    text: str | None = Field(default=None, min_length=2, max_length=500)
    tier: Tier | None = None
    use_reasoning: bool | None = None
    region_code: str | None = Field(default=None, max_length=20)
    is_active: bool | None = None
    category: Category | None = None


class QuestionOut(BaseModel):
    id: int
    text: str
    tier: str
    use_reasoning: bool
    region_code: str | None
    source: str
    is_active: bool
    category: str | None
    keyword_id: int | None


class QuestionPage(BaseModel):
    items: list[QuestionOut]
    total: int
    page: int
    page_size: int


def _out(q: Question) -> QuestionOut:
    return QuestionOut(
        id=q.id, text=q.text, tier=q.tier, use_reasoning=q.use_reasoning, region_code=q.region_code,
        source=q.source, is_active=q.is_active, category=q.category, keyword_id=q.keyword_id,
    )  # fmt: skip


def _existing_texts(access: WorkspaceAccess, brand_id: int) -> set[str]:
    return set(
        access.session.scalars(
            select(Question.text).where(Question.brand_id == brand_id, Question.deleted_at.is_(None))
        )
    )


def _question_or_404(access: WorkspaceAccess, brand_id: int, question_id: int) -> Question:
    q = access.session.get(Question, question_id)
    if q is None or q.brand_id != brand_id or q.deleted_at is not None:
        raise NotFound()
    return q


@router.get("")
def list_questions(
    access: CanView,
    brand_id: BrandId,
    tier: Tier | None = None,
    active: bool | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> QuestionPage:
    brand_or_404(access, brand_id)
    base = select(Question).where(Question.brand_id == brand_id, Question.deleted_at.is_(None))
    if tier:
        base = base.where(Question.tier == tier)
    if active is not None:
        base = base.where(Question.is_active == active)
    total = access.session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = access.session.scalars(base.order_by(Question.id).offset((page - 1) * page_size).limit(page_size))
    return QuestionPage(items=[_out(q) for q in rows], total=total, page=page, page_size=page_size)


@router.post("", status_code=201)
def create_question(body: QuestionIn, access: CanEdit, brand_id: BrandId) -> QuestionOut:
    brand_or_404(access, brand_id)
    text = body.text.strip()
    if text in _existing_texts(access, brand_id):
        raise Unprocessable("该品牌下已有相同的问题", code="DUPLICATE_QUESTION")
    q = Question(
        workspace_id=access.workspace_id, brand_id=brand_id, text=text, tier=body.tier,
        use_reasoning=body.use_reasoning, region_code=body.region_code, source="manual", category=body.category,
    )  # fmt: skip
    access.session.add(q)
    access.session.flush()
    return _out(q)


@router.patch("/{question_id}")
def update_question(
    body: QuestionPatch, access: CanEdit, brand_id: BrandId, question_id: int = Path(ge=1)
) -> QuestionOut:
    brand_or_404(access, brand_id)
    q = _question_or_404(access, brand_id, question_id)
    data = body.model_dump(exclude_unset=True)
    if "text" in data:
        data["text"] = data["text"].strip()
        if data["text"] != q.text and data["text"] in _existing_texts(access, brand_id):
            raise Unprocessable("该品牌下已有相同的问题", code="DUPLICATE_QUESTION")
    for key, value in data.items():
        setattr(q, key, value)
    q.updated_at = utcnow()
    return _out(q)


@router.delete("/{question_id}", status_code=204)
def delete_question(access: CanEdit, brand_id: BrandId, question_id: int = Path(ge=1)) -> None:
    brand_or_404(access, brand_id)
    _question_or_404(access, brand_id, question_id).deleted_at = utcnow()


class BatchTierIn(BaseModel):
    question_ids: list[int] = Field(min_length=1, max_length=1000)
    tier: Tier


class CountOut(BaseModel):
    updated: int


@router.post("/batch-tier")
def batch_tier(body: BatchTierIn, access: CanEdit, brand_id: BrandId) -> CountOut:
    brand_or_404(access, brand_id)
    n = access.session.execute(
        update(Question)
        .where(Question.brand_id == brand_id, Question.id.in_(body.question_ids), Question.deleted_at.is_(None))
        .values(tier=body.tier, updated_at=utcnow())
    ).rowcount
    return CountOut(updated=n or 0)


class ImportIn(BaseModel):
    csv: str = Field(min_length=1, max_length=2_000_000, description="表头：text[,tier,use_reasoning,region_code]")


class ImportOut(BaseModel):
    created: int
    skipped_duplicates: int


@router.post("/import")
def import_questions(body: ImportIn, access: CanEdit, brand_id: BrandId) -> ImportOut:
    """全有或全无：任何一行有误就整批拒绝并逐行列出原因，避免导入一半。"""
    brand_or_404(access, brand_id)
    reader = csv.DictReader(io.StringIO(body.csv.lstrip("﻿")))  # Excel 导出的 CSV 带 BOM
    if not reader.fieldnames or "text" not in [f.strip() for f in reader.fieldnames]:
        raise Unprocessable("CSV 需要表头，且至少包含 text 列", code="CSV_HEADER")
    existing = _existing_texts(access, brand_id)
    rows, errors, seen, skipped = [], [], set(), 0
    for lineno, raw in enumerate(reader, start=2):
        row = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        text, tier = row.get("text", ""), row.get("tier") or "longtail"
        use_reasoning = row.get("use_reasoning", "").lower() in ("1", "true", "yes", "是", "y")
        if not text:
            continue
        if not 2 <= len(text) <= 500:
            errors.append({"line": lineno, "reason": "问题长度须在 2–500 字之间"})
            continue
        if tier not in ("core", "important", "longtail", "control"):
            errors.append({"line": lineno, "reason": f"tier 不合法：{tier}"})
            continue
        if text in existing or text in seen:
            skipped += 1
            continue
        seen.add(text)
        rows.append(Question(
            workspace_id=access.workspace_id, brand_id=brand_id, text=text, tier=tier, use_reasoning=use_reasoning,
            region_code=row.get("region_code") or None, source="manual",
        ))  # fmt: skip
    if len(rows) + skipped > MAX_IMPORT_ROWS:
        raise Unprocessable(f"单次最多导入 {MAX_IMPORT_ROWS} 行", code="CSV_TOO_LARGE")
    if errors:
        raise Unprocessable("CSV 有错误，整批未导入", code="CSV_INVALID", detail=errors[:100])
    access.session.add_all(rows)
    return ImportOut(created=len(rows), skipped_duplicates=skipped)


# ---- 相似度去重（F-04） ----------------------------------------------------------------


class DupMemberOut(BaseModel):
    id: int
    text: str
    tier: str
    similarity: float = Field(description="与建议保留的那条的相似度（相邻两字的重合度，0–1）")


class DupGroupOut(BaseModel):
    keep_id: int = Field(description="建议保留：层级最高、最早建的一条")
    members: list[DupMemberOut]


class DuplicatesOut(BaseModel):
    threshold: float
    checked: int
    groups: list[DupGroupOut]


@router.get("/duplicates")
def question_duplicates(
    access: CanView, brand_id: BrandId, threshold: Annotated[float, Query(ge=0.4, le=0.95)] = lexicon.SUGGEST
) -> DuplicatesOut:  # fmt: skip
    """合并建议：语义重复的问题重复监测就是重复花钱。只给建议，合并要人工确认。"""
    brand_or_404(access, brand_id)
    rows = access.session.execute(
        select(Question.id, Question.text, Question.tier)
        .where(Question.brand_id == brand_id, Question.deleted_at.is_(None))
        .order_by(Question.id)
    ).all()
    groups = lexicon.duplicate_groups([(r.id, r.text, r.tier) for r in rows], threshold)
    out = [DupGroupOut(keep_id=g.keep_id, members=[DupMemberOut(**m.__dict__) for m in g.members]) for g in groups]
    return DuplicatesOut(threshold=threshold, checked=len(rows), groups=out)


class DedupeIn(BaseModel):
    keep_id: int = Field(ge=1)
    remove_ids: list[int] = Field(min_length=1, max_length=50)


class DedupeOut(BaseModel):
    kept: QuestionOut
    removed: int


@router.post("/dedupe")
def dedupe_questions(body: DedupeIn, access: CanEdit, brand_id: BrandId) -> DedupeOut:
    """合并：被合并的软删除（历史检测数据保留）；保留的那条没有核心词或分类时，从被合并的里补上。"""
    brand_or_404(access, brand_id)
    if body.keep_id in body.remove_ids:
        raise Unprocessable("保留的问题不能同时被合并掉")
    keep = _question_or_404(access, brand_id, body.keep_id)
    removed = [_question_or_404(access, brand_id, qid) for qid in dict.fromkeys(body.remove_ids)]
    now = utcnow()
    for q in removed:
        keep.keyword_id = keep.keyword_id or q.keyword_id
        keep.category = keep.category or q.category
        q.deleted_at, q.is_active, q.updated_at = now, False, now
    keep.updated_at = now
    access.session.flush()
    return DedupeOut(kept=_out(keep), removed=len(removed))
