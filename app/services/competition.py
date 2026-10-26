"""竞品分析（D-08、E-10，《管理端功能设计》§4.2）：竞品排名、正负面关键词标签、竞品自动发现。

- 本品一行按有效值（answer_effective，校正优先）算，与看板同一口径；其余品牌按供应商的全量排名
- 出现率的分母是窗口内的有效回答数（《技术方案》§9.2），一律带 x/n
- 品牌名按「去首尾空白 + 小写」归并；本品、已登记竞品按当前知识库现算，不依赖入库时的标记
- 自动发现 = 排名里出现过、竞品表里没有同名记录（含已忽略、已删除）的品牌。现算不落库：
  入库路径不必为「同名竞品并发插入」加锁，忽略过的品牌也不会被反复推荐
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    AnswerBrandRanking,
    AnswerKeywordEval,
    AnswerReference,
    Competitor,
    CompetitorAlias,
    Question,
)
from app.services import metrics
from app.services.metrics import AE, Filters, answer_effective
from app.services.monitoring.ingest import load_matcher

NAME_KEY = func.lower(func.btrim(AnswerBrandRanking.brand_name))
NO_RANK = 10_000  # 本品未提及时，任何上榜的竞品都算排在本品前面


def name_key(name: str) -> str:
    return name.strip().lower()


def _scoped(q, f: Filters):
    """按有效回答的范围过滤（品牌、窗口、层级、平台）。子表按 run_date 过滤，分区裁剪才生效。"""
    q = q.where(
        AE.brand_id == f.brand_id,
        AE.run_date.between(f.start, f.end),
        Question.tier.in_(f.tiers),
    )
    if f.platforms:
        q = q.where(AE.platform_code.in_(f.platforms))
    if f.question_id is not None:
        q = q.where(AE.question_id == f.question_id)
    return q


# ---- D-08 竞品排名 ---------------------------------------------------------------


@dataclass
class BrandStat:
    key: str
    name: str
    kind: str  # own / competitor / other
    answers: int = 0  # 上榜的回答数
    rank_sum: int = 0
    ranked: int = 0  # 有名次的回答数（平均名次的分母）
    top1: int = 0
    top3: int = 0
    ahead_of_own: int = 0  # 排在本品前面（或本品未提及而它上榜）的回答数
    platforms: dict[str, int] = field(default_factory=dict)

    @property
    def avg_rank(self) -> float | None:
        return None if self.ranked == 0 else round(self.rank_sum / self.ranked, 2)


def ranking_board(s: Session, f: Filters) -> tuple[list[BrandStat], metrics.Counts]:
    """窗口内的品牌出现榜：本品一行（有效值）+ 排名里的其他品牌，按出现次数降序。"""
    matcher = load_matcher(s, f.brand_id)
    own_rank = func.coalesce(AE.mention_position, NO_RANK)
    q = (
        select(
            NAME_KEY.label("k"),
            func.min(AnswerBrandRanking.brand_name).label("name"),
            AE.platform_code,
            func.count(func.distinct(AE.id)).label("answers"),
            func.coalesce(func.sum(AnswerBrandRanking.rank), 0).label("rank_sum"),
            func.count(AnswerBrandRanking.rank).label("ranked"),
            func.count().filter(AnswerBrandRanking.rank <= 1).label("top1"),
            func.count().filter(AnswerBrandRanking.rank <= 3).label("top3"),
            func.count().filter(AnswerBrandRanking.rank < own_rank).label("ahead"),
        )
        .select_from(AnswerBrandRanking)
        .join(
            answer_effective,
            (AE.id == AnswerBrandRanking.answer_id) & (AE.run_date == AnswerBrandRanking.run_date),
        )
        .join(Question, Question.id == AE.question_id)
        .where(AnswerBrandRanking.run_date.between(f.start, f.end))
        .group_by(NAME_KEY, AE.platform_code)
    )
    stats: dict[str, BrandStat] = {}
    for r in s.execute(_scoped(q, f)).mappings():
        is_own, is_comp = matcher.classify(r["k"])
        if is_own:
            continue  # 本品按有效值单独算，供应商的排名行不再计入
        st = stats.setdefault(r["k"], BrandStat(key=r["k"], name=r["name"], kind="competitor" if is_comp else "other"))
        st.answers += r["answers"]
        st.rank_sum += int(r["rank_sum"])
        st.ranked += r["ranked"]
        st.top1 += r["top1"]
        st.top3 += r["top3"]
        st.ahead_of_own += r["ahead"]
        st.platforms[r["platform_code"]] = st.platforms.get(r["platform_code"], 0) + r["answers"]
    total = metrics.total(s, f)
    by_platform = metrics.aggregate(s, f, ["platform_code"])
    own = BrandStat(
        key="__own__", name="", kind="own", answers=total.mentioned, rank_sum=total.rank_sum, ranked=total.mentioned,
        top1=total.top1, top3=total.top3,
        platforms={p: c.mentioned for (p,), c in by_platform.items() if c.mentioned},
    )  # fmt: skip
    board = sorted(stats.values(), key=lambda b: (-b.answers, b.avg_rank or NO_RANK, b.name))
    return [own, *board], total


# ---- D-08 正负面关键词标签（E-09 的入口） ------------------------------------------------


@dataclass
class KeywordTag:
    keyword: str
    nature: str
    count: int  # 出现在多少条回答里
    previous: int  # 上一个同长窗口
    questions: list[int]
    platforms: list[str]
    contexts: list[str]

    @property
    def rising(self) -> bool:
        return self.count > self.previous


def keyword_tags(s: Session, f: Filters, limit: int = 30) -> dict[str, list[KeywordTag]]:
    """评价关键词按回答数排行，正面 / 负面分开；带上一窗口的计数，负面词上升要优先处理。"""
    cur = _keyword_counts(s, f)
    prev = _keyword_counts(s, f.shifted(f.days))
    out: dict[str, list[KeywordTag]] = {"positive": [], "negative": []}
    for (kw, nature), row in cur.items():
        if nature not in out:
            continue
        previous = prev[(kw, nature)]["answers"] if (kw, nature) in prev else 0
        out[nature].append(KeywordTag(
            keyword=row["keyword"], nature=nature, count=row["answers"], previous=previous,
            questions=sorted(row["questions"]), platforms=sorted(row["platforms"]), contexts=row["contexts"][:3],
        ))  # fmt: skip
    for nature in out:
        out[nature].sort(key=lambda t: (-t.count, t.keyword))
        out[nature] = out[nature][:limit]
    return out


def _keyword_counts(s: Session, f: Filters) -> dict[tuple[str, str], dict]:
    kw_key = func.lower(func.btrim(AnswerKeywordEval.keyword))
    q = (
        select(
            kw_key.label("k"),
            AnswerKeywordEval.nature,
            func.min(AnswerKeywordEval.keyword).label("keyword"),
            func.count(func.distinct(AE.id)).label("answers"),
            func.array_agg(func.distinct(AE.question_id)).label("questions"),
            func.array_agg(func.distinct(AE.platform_code)).label("platforms"),
            func.array_agg(AnswerKeywordEval.context).filter(AnswerKeywordEval.context.is_not(None)).label("contexts"),
        )
        .select_from(AnswerKeywordEval)
        .join(
            answer_effective,
            (AE.id == AnswerKeywordEval.answer_id) & (AE.run_date == AnswerKeywordEval.run_date),
        )
        .join(Question, Question.id == AE.question_id)
        .where(AnswerKeywordEval.run_date.between(f.start, f.end), AnswerKeywordEval.nature.is_not(None))
        .group_by(kw_key, AnswerKeywordEval.nature)
    )
    return {
        (r["k"], r["nature"]): {
            "keyword": r["keyword"], "answers": r["answers"], "questions": r["questions"] or [],
            "platforms": r["platforms"] or [], "contexts": list(dict.fromkeys(r["contexts"] or [])),
        }
        for r in s.execute(_scoped(q, f)).mappings()
    }  # fmt: skip


def negative_keyword_evidence(s: Session, f: Filters, keyword: str) -> dict:
    """负面词转内容任务（E-09）要带的上下文：相关问题、原文语境、这些回答里被引用的信源。"""
    key = name_key(keyword)
    hits = (
        select(AE.id.label("answer_id"), AE.run_date, AE.question_id, AE.platform_code, AnswerKeywordEval.context)
        .select_from(AnswerKeywordEval)
        .join(
            answer_effective,
            (AE.id == AnswerKeywordEval.answer_id) & (AE.run_date == AnswerKeywordEval.run_date),
        )
        .join(Question, Question.id == AE.question_id)
        .where(
            AnswerKeywordEval.run_date.between(f.start, f.end),
            AnswerKeywordEval.nature == "negative",
            func.lower(func.btrim(AnswerKeywordEval.keyword)) == key,
        )
    )
    rows = s.execute(_scoped(hits, f)).all()
    if not rows:
        return {}
    answer_keys = {(r.answer_id, r.run_date) for r in rows}
    refs = s.execute(
        select(AnswerReference.url, AnswerReference.title, AnswerReference.domain, AnswerReference.owner_type,
               AnswerReference.answer_id, AnswerReference.run_date)
        .where(AnswerReference.run_date.between(f.start, f.end), AnswerReference.is_cited,
               AnswerReference.answer_id.in_([a for a, _ in answer_keys]))
    ).all()  # fmt: skip
    sources: dict[str, dict] = {}
    for r in refs:
        if (r.answer_id, r.run_date) not in answer_keys:
            continue
        item = sources.setdefault(r.url, {"url": r.url, "title": r.title, "domain": r.domain,
                                          "owner_type": r.owner_type, "count": 0})  # fmt: skip
        item["count"] += 1
    return {
        "answers": len(answer_keys),
        "question_ids": sorted({r.question_id for r in rows}),
        "platforms": sorted({r.platform_code for r in rows}),
        "contexts": list(dict.fromkeys(r.context for r in rows if r.context))[:5],
        "sources": sorted(sources.values(), key=lambda x: -x["count"])[:10],
    }


# ---- E-10 竞品自动发现 ------------------------------------------------------------


@dataclass
class Discovered:
    key: str
    name: str
    answers: int
    best_rank: int | None
    avg_rank: float | None
    platforms: list[str]
    last_seen: date
    sample_question_id: int


def known_names(s: Session, brand_id: int) -> set[str]:
    """竞品表里出现过的名字（含已忽略、已删除）与全部别名，用来把它们排除在待确认队列外。"""
    rows = s.execute(select(Competitor.id, Competitor.name).where(Competitor.brand_id == brand_id)).all()
    names = {name_key(n) for _, n in rows}
    if rows:
        names |= {
            name_key(a)
            for a in s.scalars(
                select(CompetitorAlias.alias).where(CompetitorAlias.competitor_id.in_([cid for cid, _ in rows]))
            )
        }
    return names


def discover(s: Session, f: Filters, limit: int = 50) -> list[Discovered]:
    matcher = load_matcher(s, f.brand_id)
    exclude = known_names(s, f.brand_id)
    q = (
        select(
            NAME_KEY.label("k"),
            func.min(AnswerBrandRanking.brand_name).label("name"),
            func.count(func.distinct(AE.id)).label("answers"),
            func.min(AnswerBrandRanking.rank).label("best"),
            func.avg(AnswerBrandRanking.rank).label("avg"),
            func.array_agg(func.distinct(AE.platform_code)).label("platforms"),
            func.max(AE.run_date).label("last_seen"),
            func.min(AE.question_id).label("qid"),
        )
        .select_from(AnswerBrandRanking)
        .join(
            answer_effective,
            (AE.id == AnswerBrandRanking.answer_id) & (AE.run_date == AnswerBrandRanking.run_date),
        )
        .join(Question, Question.id == AE.question_id)
        .where(AnswerBrandRanking.run_date.between(f.start, f.end), func.btrim(AnswerBrandRanking.brand_name) != "")
        .group_by(NAME_KEY)
    )
    out = []
    for r in s.execute(_scoped(q, f)).mappings():
        if r["k"] in exclude or matcher.classify(r["k"])[0]:
            continue
        out.append(Discovered(
            key=r["k"], name=r["name"].strip(), answers=r["answers"], best_rank=r["best"],
            avg_rank=None if r["avg"] is None else round(float(r["avg"]), 2), platforms=sorted(r["platforms"] or []),
            last_seen=r["last_seen"], sample_question_id=r["qid"],
        ))  # fmt: skip
    out.sort(key=lambda d: (-d.answers, d.best_rank or NO_RANK, d.name))
    return out[:limit]


def ignored(s: Session, brand_id: int) -> list[Competitor]:
    """忽略过的自动发现品牌：已删除的自动发现记录，可以撤销。"""
    return list(
        s.scalars(
            select(Competitor)
            .where(Competitor.brand_id == brand_id, Competitor.is_auto_found, Competitor.deleted_at.is_not(None))
            .order_by(Competitor.deleted_at.desc())
        )
    )


def group_by_platform(board: list[BrandStat], top: int = 5) -> dict[str, list[tuple[str, int]]]:
    """每个平台上榜次数最多的品牌（含本品），用来看「竞品在哪个平台垄断」。"""
    per: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for b in board:
        for p, n in b.platforms.items():
            per[p].append((b.key, n))
    return {p: sorted(items, key=lambda x: -x[1])[:top] for p, items in per.items()}
