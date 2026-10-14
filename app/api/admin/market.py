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
from app.db.models import Competitor, Question, QuestionCandidate
from app.services import competition, media, metrics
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


class CandidatePage(BaseModel):
    items: list[CandidateOut]
    total: int
    counts: dict[str, int]  # pending / adopted / rejected 各多少


class AdoptIn(BaseModel):
    tier: Literal["core", "important", "longtail", "control"] = "longtail"


def _candidate_out(c: QuestionCandidate) -> CandidateOut:
    return CandidateOut(
        id=c.id, text=c.text, occurrence_count=c.occurrence_count, platforms=c.platforms or [],
        first_seen_at=c.first_seen_at.isoformat(), last_seen_at=c.last_seen_at.isoformat(), status=c.status,
    )  # fmt: skip


@router.get("/question-candidates")
def list_candidates(
    access: CanView,
    brand_id: BrandId,
    status: Literal["pending", "adopted", "rejected"] = "pending",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> CandidatePage:
    """出现次数多的排前面：平台反复推荐的追问，往往就是用户下一步真实会问的。"""
    s = access.session
    brand_or_404(access, brand_id)
    base = select(QuestionCandidate).where(QuestionCandidate.brand_id == brand_id)
    counts = dict(
        s.execute(
            select(QuestionCandidate.status, func.count())
            .where(QuestionCandidate.brand_id == brand_id)
            .group_by(QuestionCandidate.status)
        ).all()
    )
    rows = s.scalars(
        base.where(QuestionCandidate.status == status)
        .order_by(
            QuestionCandidate.occurrence_count.desc(), QuestionCandidate.last_seen_at.desc(), QuestionCandidate.id
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return CandidatePage(
        items=[_candidate_out(c) for c in rows],
        total=counts.get(status, 0),
        counts={k: counts.get(k, 0) for k in ("pending", "adopted", "rejected")},
    )


def _candidate_or_404(access: WorkspaceAccess, brand_id: int, candidate_id: int) -> QuestionCandidate:
    c = access.session.get(QuestionCandidate, candidate_id)
    if c is None or c.brand_id != brand_id:
        raise NotFound()
    return c


@router.post("/question-candidates/{candidate_id}/adopt")
def adopt_candidate(
    body: AdoptIn, access: CanEditQuestions, brand_id: BrandId, candidate_id: int = Path(ge=1)
) -> CandidateOut:
    """采纳：建正式问题（来源 recommended），默认长尾层——新问题先低频跑，有价值再升层，控成本。"""
    s = access.session
    brand_or_404(access, brand_id)
    c = _candidate_or_404(access, brand_id, candidate_id)
    if c.status != "pending":
        raise Conflict("这条候选已经处理过")
    exists = s.scalar(
        select(Question.id).where(Question.brand_id == brand_id, Question.text == c.text, Question.deleted_at.is_(None))
    )
    if exists:
        raise Conflict("正式问题库里已有相同的问题")
    s.add(
        Question(workspace_id=access.workspace_id, brand_id=brand_id, text=c.text, tier=body.tier, source="recommended")
    )
    c.status = "adopted"
    s.flush()
    return _candidate_out(c)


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
