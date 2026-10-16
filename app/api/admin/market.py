"""竞品与内容生态：竞品排名 + 正负面关键词（D-08）、视频统计（D-09）、竞品自动发现（E-10）、
推荐追问候选池（B-20），《API 接口规范》§4、§5。全部按规则计算，零 LLM 成本。
"""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.admin.common import (
    brand_or_404,
    csv_param,
    flush_or_conflict,
    platform_names,
    resolve_window,
    tier_param,
)
from app.api.admin.monitoring import RateOut, WindowOut
from app.api.deps import WorkspaceAccess, require
from app.core.errors import Conflict, NotFound
from app.core.timeutil import utcnow
from app.db.models import Competitor, Keyword, Question, QuestionCandidate
from app.services import competition, jobs, lexicon, media, metrics
from app.services.metrics import Filters
from app.services.monitoring import sources
from app.services.permissions import Perm

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}", tags=["market"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanEditKnowledge = Annotated[WorkspaceAccess, Depends(require(Perm.EDIT_KNOWLEDGE))]
CanEditQuestions = Annotated[WorkspaceAccess, Depends(require(Perm.EDIT_MONITOR_CONFIG))]
BrandId = Annotated[int, Path(ge=1)]


def _filters(access: WorkspaceAccess, brand_id: int, end, days, tiers, platforms) -> Filters:
    start, end, _ = resolve_window(access.session, brand_id, end, days)
    return Filters(brand_id, start, end, tier_param(tiers), csv_param(platforms))


# ---- D-08 竞品排名 + 正负面关键词 ------------------------------------------------------


class BoardRow(BaseModel):
    key: str
    name: str
    kind: Literal["own", "competitor", "other"]
    appearance: RateOut  # 上榜（或本品被提及）的回答数 / 有效回答数
    avg_rank: float | None
    top1: int
    top3: int
    ahead_of_own: int  # 排在本品前面（或本品未提及而它上榜）的回答数；本品行为 0
    platforms: dict[str, int]


class PlatformTop(BaseModel):
    platform_code: str
    platform_name: str
    valid: int  # 该平台有效回答数
    leaders: list[BoardRow]  # 上榜次数最多的前 5 个品牌（含本品）


class KeywordTagOut(BaseModel):
    keyword: str
    nature: str
    count: int  # 出现在多少条回答里
    previous: int  # 上一个同长窗口
    rising: bool
    questions: list[int]
    platforms: list[str]
    contexts: list[str]


class CompetitorsOut(BaseModel):
    window: WindowOut
    valid_answers: int
    board: list[BoardRow]
    by_platform: list[PlatformTop]
    positive: list[KeywordTagOut]
    negative: list[KeywordTagOut]  # 每个负面词都可以一键转内容任务（E-09）


def _board_row(b: competition.BrandStat, n: int, brand_name: str) -> BoardRow:
    return BoardRow(
        key=b.key, name=brand_name if b.kind == "own" else b.name, kind=b.kind,
        appearance=RateOut(value=metrics.ratio(b.answers, n), x=b.answers, n=n), avg_rank=b.avg_rank,
        top1=b.top1, top3=b.top3, ahead_of_own=b.ahead_of_own, platforms=b.platforms,
    )  # fmt: skip


@router.get("/monitor/competitors")
def competitors(
    access: CanView,
    brand_id: BrandId,
    end: date | None = None,
    days: int = Query(default=30, ge=1, le=90),
    tiers: str | None = None,
    platforms: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
) -> CompetitorsOut:
    """本品按有效值（校正优先），其余品牌按供应商的全量排名；已登记的竞品按当前知识库现算。"""
    s = access.session
    brand = brand_or_404(access, brand_id)
    f = _filters(access, brand_id, end, days, tiers, platforms)
    board, total = competition.ranking_board(s, f)
    by_platform_valid = {k[0]: c.n for k, c in metrics.aggregate(s, f, ["platform_code"]).items()}
    names = platform_names(s)
    rows = {b.key: b for b in board}
    tags = competition.keyword_tags(s, f)
    return CompetitorsOut(
        window=WindowOut(start=f.start, end=f.end),
        valid_answers=total.n,
        board=[_board_row(b, total.n, brand.name) for b in board[: limit + 1]],
        by_platform=[
            PlatformTop(
                platform_code=p, platform_name=names.get(p, p), valid=by_platform_valid.get(p, 0),
                leaders=[_board_row(_only(rows[k], p), by_platform_valid.get(p, 0), brand.name) for k, _ in leaders],
            )
            for p, leaders in sorted(competition.group_by_platform(board).items())
        ],
        positive=[KeywordTagOut(**t.__dict__, rising=t.rising) for t in tags["positive"]],
        negative=[KeywordTagOut(**t.__dict__, rising=t.rising) for t in tags["negative"]],
    )  # fmt: skip


def _only(b: competition.BrandStat, platform: str) -> competition.BrandStat:
    """平台榜里只看该平台的出现次数；名次类指标沿用整体值（按平台再拆一次样本太小）。"""
    return competition.BrandStat(
        key=b.key, name=b.name, kind=b.kind, answers=b.platforms.get(platform, 0), rank_sum=b.rank_sum,
        ranked=b.ranked, top1=b.top1, top3=b.top3, ahead_of_own=b.ahead_of_own, platforms={},
    )  # fmt: skip


# ---- D-09 视频统计 + 结论 ------------------------------------------------------------


class PlatformVideoOut(BaseModel):
    platform_code: str
    platform_name: str
    with_video: RateOut  # 带视频的回答 / 有效回答
    refs: int
    sources: dict[str, int]


class TopVideoOut(BaseModel):
    url: str | None
    title: str | None
    author: str | None
    source: str
    count: int
    platforms: list[str]


class VideosOut(BaseModel):
    window: WindowOut
    conclusions: list[str]  # 规则生成的结论式提示，样本不够时不下结论
    platforms: list[PlatformVideoOut]
    sources: dict[str, int]
    top_videos: list[TopVideoOut]


@router.get("/monitor/videos")
def videos(
    access: CanView,
    brand_id: BrandId,
    end: date | None = None,
    days: int = Query(default=30, ge=1, le=90),
    tiers: str | None = None,
    platforms: str | None = None,
) -> VideosOut:
    s = access.session
    brand_or_404(access, brand_id)
    f = _filters(access, brand_id, end, days, tiers, platforms)
    names = platform_names(s)
    r = media.report(s, f, names)
    return VideosOut(
        window=WindowOut(start=f.start, end=f.end),
        conclusions=r.conclusions,
        platforms=[
            PlatformVideoOut(
                platform_code=p.platform_code, platform_name=names.get(p.platform_code, p.platform_code),
                with_video=RateOut(value=metrics.ratio(p.with_video, p.answers), x=p.with_video, n=p.answers),
                refs=p.refs, sources=dict(p.sources.most_common()),
            )
            for p in r.platforms
        ],
        sources=dict(r.sources.most_common()),
        top_videos=[TopVideoOut(**v.__dict__) for v in r.top_videos],
    )  # fmt: skip


# ---- E-10 竞品自动发现 -----------------------------------------------------------------


class DiscoveredOut(BaseModel):
    name: str
    answers: int
    best_rank: int | None
    avg_rank: float | None
    platforms: list[str]
    last_seen: date
    sample_question: str | None


class IgnoredOut(BaseModel):
    name: str
    ignored_at: str


class DiscoveryOut(BaseModel):
    window: WindowOut
    pending: list[DiscoveredOut]
    ignored: list[IgnoredOut]


@router.get("/competitors/discovered")
def discovered(
    access: CanView,
    brand_id: BrandId,
    end: date | None = None,
    days: int = Query(default=30, ge=1, le=90),
) -> DiscoveryOut:
    """排名里出现过、竞品表里还没有同名记录的品牌，按出现次数排（新品牌的待确认队列）。"""
    s = access.session
    brand_or_404(access, brand_id)
    f = _filters(access, brand_id, end, days, None, None)
    found = competition.discover(s, f)
    qids = {d.sample_question_id for d in found}
    texts = dict(s.execute(select(Question.id, Question.text).where(Question.id.in_(qids))).all()) if qids else {}
    return DiscoveryOut(
        window=WindowOut(start=f.start, end=f.end),
        pending=[
            DiscoveredOut(name=d.name, answers=d.answers, best_rank=d.best_rank, avg_rank=d.avg_rank,
                          platforms=d.platforms, last_seen=d.last_seen, sample_question=texts.get(d.sample_question_id))
            for d in found
        ],
        ignored=[IgnoredOut(name=c.name, ignored_at=c.deleted_at.isoformat())
                 for c in competition.ignored(s, brand_id)],
    )  # fmt: skip


class ResolveIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    decision: Literal["confirm", "ignore", "restore"]


class ResolveOut(BaseModel):
    name: str
    decision: str
    competitor_id: int | None


@router.post("/competitors/discovered/resolve")
def resolve_discovered(body: ResolveIn, access: CanEditKnowledge, brand_id: BrandId) -> ResolveOut:
    """确认 = 建竞品（标记为自动发现）；忽略 = 建一条已删除的标记，之后不再推荐；恢复 = 撤销忽略。"""
    s = access.session
    brand_or_404(access, brand_id)
    name = body.name.strip()
    key = competition.name_key(name)
    same = list(
        s.scalars(
            select(Competitor).where(Competitor.brand_id == brand_id, func.lower(func.btrim(Competitor.name)) == key)
        )
    )
    if body.decision == "restore":
        marks = [c for c in same if c.is_auto_found and c.deleted_at is not None]
        if not marks:
            raise NotFound("没有找到这个已忽略的品牌")
        for c in marks:
            s.delete(c)
        s.flush()
        return ResolveOut(name=name, decision="restore", competitor_id=None)
    if same or key in competition.known_names(s, brand_id):
        raise Conflict("竞品表里已有同名记录（或别名）")
    c = Competitor(
        workspace_id=access.workspace_id, brand_id=brand_id, name=name, is_auto_found=True,
        is_confirmed=body.decision == "confirm", deleted_at=None if body.decision == "confirm" else utcnow(),
    )  # fmt: skip
    s.add(c)
    flush_or_conflict(access, "竞品表里已有同名记录")
    if body.decision == "confirm":
        sources.reclassify_rankings(s, brand_id)  # 历史排名里这个品牌从此算「已知竞品」
    return ResolveOut(name=name, decision=body.decision, competitor_id=c.id if body.decision == "confirm" else None)


# ---- B-20 推荐追问候选池 ---------------------------------------------------------------


class CandidateOut(BaseModel):
    id: int
    text: str
    occurrence_count: int
    platforms: list[str]
    first_seen_at: str
    last_seen_at: str
    status: str
    origin: str = Field(description="recommended：平台推荐追问；expand：语义扩展（F-03）")
    keyword_id: int | None
    keyword: str | None
    category: str | None
    tier_suggestion: str | None = Field(description="分类建议给的层级；采纳时不传 tier 就用它，没有建议用长尾")
    similar_question: str | None = Field(default=None, description="正式问题库里最相近的问题（相似度 ≥ 0.6，F-04）")
    similarity: float | None = None


class CandidatePage(BaseModel):
    items: list[CandidateOut]
    total: int
    counts: dict[str, int]  # pending / adopted / rejected 各多少
    unclassified: int = Field(description="本品牌待处理候选里还没有分类建议的条数（不随来源 / 核心词筛选）")


class AdoptIn(BaseModel):
    tier: Literal["core", "important", "longtail", "control"] | None = None


def _candidate_out(c: QuestionCandidate, keywords: dict[int, str] | None = None,
                   similar: tuple[str, float] | None = None) -> CandidateOut:  # fmt: skip
    return CandidateOut(
        id=c.id, text=c.text, occurrence_count=c.occurrence_count, platforms=c.platforms or [],
        first_seen_at=c.first_seen_at.isoformat(), last_seen_at=c.last_seen_at.isoformat(), status=c.status,
        origin=c.origin, keyword_id=c.keyword_id, keyword=(keywords or {}).get(c.keyword_id or 0),
        category=c.category, tier_suggestion=c.tier_suggestion,
        similar_question=similar[0] if similar else None, similarity=round(similar[1], 2) if similar else None,
    )  # fmt: skip


@router.get("/question-candidates")
def list_candidates(
    access: CanView,
    brand_id: BrandId,
    status: Literal["pending", "adopted", "rejected"] = "pending",
    origin: Literal["recommended", "expand"] | None = None,
    keyword_id: Annotated[int | None, Query(ge=1)] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> CandidatePage:
    """出现次数多的排前面：平台反复推荐的追问，往往就是用户下一步真实会问的。
    待处理的候选标出正式问题库里最相近的问题，采纳前就能看到是不是重复（F-04）。"""
    s = access.session
    brand_or_404(access, brand_id)
    scope = [QuestionCandidate.brand_id == brand_id]
    if origin:
        scope.append(QuestionCandidate.origin == origin)
    if keyword_id:
        scope.append(QuestionCandidate.keyword_id == keyword_id)
    counts = dict(
        s.execute(select(QuestionCandidate.status, func.count()).where(*scope).group_by(QuestionCandidate.status)).all()
    )
    unclassified = s.scalar(select(func.count()).select_from(QuestionCandidate).where(  # 分类按品牌整体做，不随筛选
        QuestionCandidate.brand_id == brand_id, QuestionCandidate.status == "pending",
        QuestionCandidate.tier_suggestion.is_(None))) or 0  # fmt: skip
    order = (QuestionCandidate.occurrence_count.desc(), QuestionCandidate.last_seen_at.desc(), QuestionCandidate.id)
    rows = list(s.scalars(
        select(QuestionCandidate).where(*scope, QuestionCandidate.status == status)
        .order_by(*order).offset((page - 1) * page_size).limit(page_size)
    ))  # fmt: skip
    keywords = dict(s.execute(select(Keyword.id, Keyword.term).where(Keyword.brand_id == brand_id)).all())
    index = lexicon.Index()
    if status == "pending" and rows:
        for text in s.scalars(
            select(Question.text).where(Question.brand_id == brand_id, Question.deleted_at.is_(None))
        ):
            index.add(text)
    return CandidatePage(
        items=[_candidate_out(c, keywords, index.match(c.text) if index.items else None) for c in rows],
        total=counts.get(status, 0),
        counts={k: counts.get(k, 0) for k in ("pending", "adopted", "rejected")},
        unclassified=unclassified,
    )


def _candidate_or_404(access: WorkspaceAccess, brand_id: int, candidate_id: int) -> QuestionCandidate:
    c = access.session.get(QuestionCandidate, candidate_id)
    if c is None or c.brand_id != brand_id:
        raise NotFound()
    return c


def _adopt(access: WorkspaceAccess, brand_id: int, c: QuestionCandidate, tier: str | None) -> None:
    """采纳：建正式问题。层级优先用请求里的，其次用分类建议，都没有用长尾——新问题先低频跑，有价值再升层，控成本。"""
    s = access.session
    if c.status != "pending":
        raise Conflict("这条候选已经处理过")
    exists = s.scalar(
        select(Question.id).where(Question.brand_id == brand_id, Question.text == c.text, Question.deleted_at.is_(None))
    )
    if exists:
        raise Conflict("正式问题库里已有相同的问题")
    s.add(Question(
        workspace_id=access.workspace_id, brand_id=brand_id, text=c.text, tier=tier or c.tier_suggestion or "longtail",
        source="expand" if c.origin == "expand" else "recommended", keyword_id=c.keyword_id, category=c.category,
    ))  # fmt: skip
    c.status = "adopted"


@router.post("/question-candidates/{candidate_id}/adopt")
def adopt_candidate(
    body: AdoptIn, access: CanEditQuestions, brand_id: BrandId, candidate_id: int = Path(ge=1)
) -> CandidateOut:
    brand_or_404(access, brand_id)
    c = _candidate_or_404(access, brand_id, candidate_id)
    _adopt(access, brand_id, c, body.tier)
    access.session.flush()
    return _candidate_out(c)


class BatchIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)
    tier: Literal["core", "important", "longtail", "control"] | None = Field(
        default=None, description="只对采纳有效；不传则各条用自己的分类建议"
    )


class BatchOut(BaseModel):
    done: int
    skipped: list[int] = Field(description="已处理过、或正式库里已有相同问题而跳过的候选")


@router.post("/question-candidates/adopt-batch")
def adopt_batch(body: BatchIn, access: CanEditQuestions, brand_id: BrandId) -> BatchOut:
    """批量勾选加入监控（《管理端功能设计》§3.3）。逐条处理，冲突的跳过不中断。"""
    brand_or_404(access, brand_id)
    out = BatchOut(done=0, skipped=[])
    for cid in dict.fromkeys(body.ids):
        c = _candidate_or_404(access, brand_id, cid)
        try:
            with access.session.begin_nested():
                _adopt(access, brand_id, c, body.tier)
                access.session.flush()
            out.done += 1
        except Conflict:
            out.skipped.append(cid)
    return out


@router.post("/question-candidates/reject-batch")
def reject_batch(body: BatchIn, access: CanEditQuestions, brand_id: BrandId) -> BatchOut:
    brand_or_404(access, brand_id)
    out = BatchOut(done=0, skipped=[])
    for cid in dict.fromkeys(body.ids):
        c = _candidate_or_404(access, brand_id, cid)
        if c.status != "pending":
            out.skipped.append(cid)
            continue
        c.status = "rejected"
        out.done += 1
    access.session.flush()
    return out


class ClassifyJobOut(BaseModel):
    task_id: str


@router.post("/question-candidates/classify", status_code=202)
def classify_candidates(access: CanEditQuestions, brand_id: BrandId) -> ClassifyJobOut:
    """候选分类与层级建议（会产生少量费用）：只处理还没有建议的待处理候选，每次最多 200 条。"""
    from app.tasks.content import classify_candidates as task

    brand_or_404(access, brand_id)
    if jobs.active("question_classify", access.workspace_id, brand_id=brand_id):
        raise Conflict("分类任务还在进行中", code="JOB_RUNNING")
    job = jobs.create("question_classify", workspace_id=access.workspace_id, created_by=access.user.id,
                      params={"brand_id": brand_id})  # fmt: skip
    task.delay(job.id, access.workspace_id, brand_id)
    return ClassifyJobOut(task_id=str(job.public_id))


@router.post("/question-candidates/{candidate_id}/reject")
def reject_candidate(access: CanEditQuestions, brand_id: BrandId, candidate_id: int = Path(ge=1)) -> CandidateOut:
    """拒绝后不再出现在待处理列表里，但仍然计数（以后想回头看依然有数据）。"""
    brand_or_404(access, brand_id)
    c = _candidate_or_404(access, brand_id, candidate_id)
    if c.status != "pending":
        raise Conflict("这条候选已经处理过")
    c.status = "rejected"
    access.session.flush()
    return _candidate_out(c)
