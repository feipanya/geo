"""内容闭环的诊断视图：四象限汇总（E-01）、检索词图谱（E-02）、检索词覆盖缺口（E-03），《API 接口规范》§6。

全部是规则计算，零 LLM 成本。检索词直接从 raw_answer.search_keywords 现算——MVP 量级下一个月
不过几千行；search_keyword_stat 聚合表等历史变长、查询变慢时再启用（《功能需求清单》§K 原则 2）。
"""

from collections import Counter, defaultdict
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.api.admin.common import (
    brand_or_404,
    csv_param,
    platform_names,
    resolve_window,
    tier_param,
)
from app.api.admin.monitoring import WindowOut
from app.api.deps import WorkspaceAccess, require
from app.db.models import Article, Question
from app.services import analysis, metrics, rewrites
from app.services.metrics import Filters
from app.services.permissions import Perm

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}", tags=["insights"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
BrandId = Annotated[int, Path(ge=1)]

QUADRANT_GUIDE = {
    "ideal": ("理想态", "我的内容被引用且品牌被提及", "复制该内容模式"),
    "cited_no_brand": ("被采信但品牌隐形", "我的内容被引用，但回答没提品牌", "改写，强化品牌与观点绑定"),
    "found_not_cited": ("搜到没被引用", "我的内容被搜到但没被引用", "说服力不足：结构调整、结论与数据前置"),
    "not_found": ("没被搜到", "我的内容没出现在信源里", "换发布平台，标题对齐模型改写后的检索词"),
}


def _filters(access: WorkspaceAccess, brand_id: int, end, days, tiers, platforms) -> Filters:
    start, end, _ = resolve_window(access.session, brand_id, end, days)
    return Filters(brand_id, start, end, tier_param(tiers), csv_param(platforms))


# ---- E-01 四象限 ----------------------------------------------------------------


class QuadrantCell(BaseModel):
    quadrant: str
    label: str
    meaning: str
    action: str
    x: int
    n: int
    value: float | None


class QuadrantRow(BaseModel):
    key: str
    label: str
    n: int
    cells: dict[str, int]
    dominant: str | None  # 占比最高的象限，用来排优先级


class QuadrantsOut(BaseModel):
    window: WindowOut
    overall: list[QuadrantCell]
    by_platform: list[QuadrantRow]
    by_question: list[QuadrantRow]  # 「没被搜到」多的排前面：最该补内容的问题


def _row(key: str, label: str, cells: dict[str, int]) -> QuadrantRow:
    n = sum(cells.values())
    dominant = max(analysis.QUADRANTS, key=lambda q: cells[q]) if n else None
    return QuadrantRow(key=key, label=label, n=n, cells=cells, dominant=dominant)


@router.get("/tracking/quadrants")
def quadrants(
    access: CanView,
    brand_id: BrandId,
    end: date | None = None,
    days: int = Query(default=7, ge=1, le=90),
    tiers: str | None = None,
    platforms: str | None = None,
) -> QuadrantsOut:
    s = access.session
    brand_or_404(access, brand_id)
    f = _filters(access, brand_id, end, days, tiers, platforms)
    overall = analysis.quadrant_counts(s, f).get(None, dict.fromkeys(analysis.QUADRANTS, 0))
    n = sum(overall.values())
    names = platform_names(s)
    by_q = analysis.quadrant_counts(s, f, "question_id")
    texts = dict(s.execute(select(Question.id, Question.text).where(Question.id.in_(list(by_q)))).all()) if by_q else {}
    question_rows = [_row(str(qid), texts.get(qid, str(qid)), cells) for qid, cells in by_q.items()]
    question_rows.sort(key=lambda r: (-(r.cells["not_found"] / r.n if r.n else 0), -r.n))
    return QuadrantsOut(
        window=WindowOut(start=f.start, end=f.end),
        overall=[
            QuadrantCell(
                quadrant=q,
                label=QUADRANT_GUIDE[q][0],
                meaning=QUADRANT_GUIDE[q][1],
                action=QUADRANT_GUIDE[q][2],
                x=overall[q],
                n=n,
                value=metrics.ratio(overall[q], n),
            )
            for q in analysis.QUADRANTS
        ],  # fmt: skip
        by_platform=[
            _row(p, names.get(p, p), cells)
            for p, cells in sorted(analysis.quadrant_counts(s, f, "platform_code").items())
        ],
        by_question=question_rows,
    )


# ---- E-02 检索词图谱 --------------------------------------------------------------


class KeywordStat(BaseModel):
    keyword: str
    occurrence: int  # 出现次数（一条回答里一个词算一次）
    answers: int
    questions: int
    by_platform: dict[str, int]


class QuestionRewrite(BaseModel):
    question_id: int
    question: str
    by_platform: dict[str, list[str]]  # 同一问题在各平台被改写成的检索词（高频在前，各取前 5）
    shared: list[str]  # 两个及以上平台都用过的词
    union: int  # 各平台检索词并集的大小；重合度 = len(shared) / union


class PatternDef(BaseModel):
    key: str
    label: str


class PlatformPatternOut(BaseModel):
    platform_code: str
    answers: int
    keywords: int  # 改写模式占比的分母
    avg_per_answer: float
    avg_length: float
    counts: dict[str, int]  # 模式 → 命中的检索词数（一个词可命中多个模式）


class KeywordGraphOut(BaseModel):
    window: WindowOut
    platforms: dict[str, str]  # code → 名称，表头用
    total_answers: int
    keywords: list[KeywordStat]
    rewrites: list[QuestionRewrite]
    patterns: list[PatternDef]
    platform_patterns: list[PlatformPatternOut]
    insights: list[str]  # 规则生成的改写模式结论，样本不足时为空


@router.get("/search-keywords/graph")
def keyword_graph(
    access: CanView,
    brand_id: BrandId,
    end: date | None = None,
    days: int = Query(default=30, ge=1, le=90),
    tiers: str | None = None,
    platforms: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
) -> KeywordGraphOut:
    """词频排行（前端另以词云呈现）、平台改写对比、改写模式分析（各平台检索词的修饰模式占比 + 规则结论）。"""
    s = access.session
    brand_or_404(access, brand_id)
    f = _filters(access, brand_id, end, days, tiers, platforms)
    rows = analysis.keyword_rows(s, f)
    occurrence: Counter[str] = Counter()
    answers: dict[str, set[int]] = defaultdict(set)
    questions: dict[str, set[int]] = defaultdict(set)
    by_platform: dict[str, Counter[str]] = defaultdict(Counter)
    per_question: dict[int, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    for r in rows:
        occurrence[r.keyword] += 1
        answers[r.keyword].add(r.answer_id)
        questions[r.keyword].add(r.question_id)
        by_platform[r.keyword][r.platform_code] += 1
        per_question[r.question_id][r.platform_code][r.keyword] += 1
    names = platform_names(s)
    seen_platforms = sorted({r.platform_code for r in rows})
    texts = (
        dict(s.execute(select(Question.id, Question.text).where(Question.id.in_(list(per_question)))).all())
        if per_question
        else {}
    )
    own_terms, comp_terms = analysis.brand_terms(s, brand_id)
    report = rewrites.analyze(rows, texts, own_terms, comp_terms, names)
    return KeywordGraphOut(
        window=WindowOut(start=f.start, end=f.end),
        platforms={p: names.get(p, p) for p in seen_platforms},
        patterns=[PatternDef(key=k, label=v) for k, v in rewrites.LABELS.items()],
        platform_patterns=[PlatformPatternOut(**p.__dict__) for p in report.platforms],
        insights=report.insights,
        total_answers=len({r.answer_id for r in rows}),
        keywords=[
            KeywordStat(
                keyword=k,
                occurrence=n,
                answers=len(answers[k]),
                questions=len(questions[k]),
                by_platform=dict(by_platform[k]),
            )
            for k, n in occurrence.most_common(limit)
        ],  # fmt: skip
        rewrites=[
            QuestionRewrite(
                question_id=qid,
                question=texts.get(qid, str(qid)),
                by_platform={p: [k for k, _ in c.most_common(5)] for p, c in sorted(plats.items())},
                shared=report.overlaps[qid].shared,
                union=report.overlaps[qid].union,
            )
            for qid, plats in sorted(per_question.items())
        ],  # fmt: skip
    )


# ---- E-03 覆盖缺口 ---------------------------------------------------------------


class KeywordGap(BaseModel):
    keyword: str
    occurrence: int
    answers: int
    platforms: list[str]
    questions: list[str]


class KeywordGapsOut(BaseModel):
    window: WindowOut
    rule: str
    gaps: list[KeywordGap]
    covered_count: int


@router.get("/search-keywords/gaps")
def keyword_gaps(
    access: CanView,
    brand_id: BrandId,
    end: date | None = None,
    days: int = Query(default=30, ge=1, le=90),
    tiers: str | None = None,
    platforms: str | None = None,
    min_occurrence: int = Query(default=2, ge=1),
    limit: int = Query(default=50, ge=1, le=500),
) -> KeywordGapsOut:
    """高频但没有内容覆盖的检索词。「一键建选题」等 M4 有文章生成再接（MVP 只出清单）。"""
    s = access.session
    brand_or_404(access, brand_id)
    f = _filters(access, brand_id, end, days, tiers, platforms)
    rows = analysis.keyword_rows(s, f)
    occurrence: Counter[str] = Counter()
    answers: dict[str, set[int]] = defaultdict(set)
    plats: dict[str, set[str]] = defaultdict(set)
    qids: dict[str, set[int]] = defaultdict(set)
    own_hit: set[str] = set()
    for r in rows:
        occurrence[r.keyword] += 1
        answers[r.keyword].add(r.answer_id)
        plats[r.keyword].add(r.platform_code)
        qids[r.keyword].add(r.question_id)
        if r.has_own:
            own_hit.add(r.keyword)
    targeted = _targeted_keywords(access, brand_id, set(occurrence))
    covered = own_hit | targeted
    texts = dict(s.execute(select(Question.id, Question.text).where(Question.brand_id == brand_id)).all())
    gaps = [
        KeywordGap(keyword=k, occurrence=n, answers=len(answers[k]), platforms=sorted(plats[k]),
                   questions=sorted(texts.get(q, str(q)) for q in qids[k]))
        for k, n in occurrence.most_common()
        if k not in covered and n >= min_occurrence
    ][:limit]  # fmt: skip
    return KeywordGapsOut(
        window=WindowOut(start=f.start, end=f.end),
        rule="模型用这个词搜索时，信源里从没出现过我的内容，且没有登记文章以它为目标词或在标题里包含它",
        gaps=gaps,
        covered_count=len(covered & set(occurrence)),
    )


def _targeted_keywords(access: WorkspaceAccess, brand_id: int, keywords: set[str]) -> set[str]:
    rows = access.session.execute(
        select(Article.title, Article.target_keywords).where(Article.brand_id == brand_id, Article.deleted_at.is_(None))
    ).all()
    hit: set[str] = set()
    for title, targets in rows:
        lowered_title = (title or "").lower()
        target_set = {t.strip().lower() for t in targets or ()}
        hit |= {k for k in keywords if k in target_set or k in lowered_title}
    return hit
