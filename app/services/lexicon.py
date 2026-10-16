"""词库（《管理端功能设计》§3.2 – §3.3）：客户方向分析（F-02）、核心词、语义扩展（F-03）、相似度去重（F-04）、候选分类。

- 扩词之前先想清楚客户卖给谁、解决什么场景：方向分析用联网搜索，每个客群 / 场景给出核心词，一键转进词库
- 语义扩展的结果进候选池（origin='expand'），与推荐追问同一套采纳 / 拒绝——问题表里的问题默认参与监测，
  扩出来就直接监测等于直接花钱
- 去重是规则算法、零成本：去掉标点空白与句尾语气词后按相邻两字的 Jaccard 相似度判断，0.6 以上算重复。
  入池前与已有问题、已有候选、同批之间都去重；已有问题之间的重复给出合并建议，人工确认后合并
- 调用模型期间不持有数据库连接（《部署与运维方案》§3.1）：先在会话里备好变量，关掉会话再调用
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from app.core.logging import get_logger
from app.db.models import (
    Brand,
    BrandAlias,
    Competitor,
    DirectionAnalysis,
    KbChunk,
    KbDocument,
    Keyword,
    Question,
    QuestionCandidate,
    Workspace,
)
from app.db.session import workspace_session
from app.llm import gateway
from app.llm.base import LLMError
from app.llm.schemas.lexicon import ClassifyOut, DirectionOut, ExpandOut
from app.services import candidates

log = get_logger(__name__)
SIMILAR = 0.6  # 扩词入池时自动丢弃的门槛：宁可漏掉几条重复，也不误删一条不同的问题
SUGGEST = 0.5  # 已有问题之间给合并建议的门槛：人工确认，可以放宽
CATEGORIES = ("brand_core", "scene_pain", "competitor_compare", "category_industry")
TIER_ORDER = {"core": 0, "important": 1, "longtail": 2, "control": 3}
CLASSIFY_BATCH = 50
CLASSIFY_MAX = 200
KB_SUMMARY_CHARS = 6000
_PUNCT = re.compile(r"[\W_]+")
_TAIL = re.compile(r"[吗呢呀啊吧么嘛]+$")


# ---- 相似度（F-04） ------------------------------------------------------------------


def norm(text: str) -> str:
    return _TAIL.sub("", _PUNCT.sub("", text.lower()))


def grams(text: str) -> frozenset[str]:
    t = norm(text)
    return frozenset(t[i : i + 2] for i in range(len(t) - 1)) or frozenset([t])


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    if min(len(a), len(b)) / max(len(a), len(b)) < SIMILAR / 2:  # 长度差太多不可能相似，省掉集合运算
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


@dataclass
class Index:
    """已有文本的相似度索引：入池前去重用。"""

    items: list[tuple[str, frozenset[str]]] = field(default_factory=list)

    def add(self, text: str) -> None:
        self.items.append((text, grams(text)))

    def match(self, text: str, threshold: float = SIMILAR) -> tuple[str, float] | None:
        g = grams(text)
        best = max(((t, similarity(g, other)) for t, other in self.items), key=lambda x: x[1], default=None)
        return best if best and best[1] >= threshold else None


@dataclass
class DupMember:
    id: int
    text: str
    tier: str
    similarity: float  # 与建议保留的那条的相似度


@dataclass
class DupGroup:
    keep_id: int
    members: list[DupMember]


def duplicate_groups(rows: list[tuple[int, str, str]], threshold: float = SIMILAR) -> list[DupGroup]:
    """rows: (id, text, tier)。并查集把相似的问题连成组；每组建议保留层级最高、最早建的一条。"""
    gs = [grams(t) for _, t, _ in rows]
    parent = list(range(len(rows)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            if similarity(gs[i], gs[j]) >= threshold:
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(rows)):
        groups.setdefault(find(i), []).append(i)
    out = []
    for idx in groups.values():
        if len(idx) < 2:
            continue
        keep = min(idx, key=lambda i: (TIER_ORDER.get(rows[i][2], 9), rows[i][0]))
        members = [DupMember(rows[i][0], rows[i][1], rows[i][2], round(similarity(gs[keep], gs[i]), 2)) for i in idx]
        members.sort(key=lambda m: (m.id != rows[keep][0], -m.similarity, m.id))
        out.append(DupGroup(rows[keep][0], members))
    out.sort(key=lambda g: -len(g.members))
    return out


# ---- 上下文 ----------------------------------------------------------------------------


@dataclass
class BrandContext:
    name: str
    aliases: list[str]
    competitors: list[str]
    industry: str | None
    description: str | None
    audiences: list[str]


def brand_context(s, brand_id: int) -> BrandContext:
    brand = s.get(Brand, brand_id)
    ws = s.get(Workspace, brand.workspace_id)
    aliases = list(s.scalars(select(BrandAlias.alias).where(BrandAlias.brand_id == brand_id)))
    competitors = list(s.scalars(select(Competitor.name).where(
        Competitor.brand_id == brand_id, Competitor.deleted_at.is_(None), Competitor.is_confirmed)))  # fmt: skip
    latest = s.scalar(select(DirectionAnalysis.audiences).where(DirectionAnalysis.brand_id == brand_id)
                      .order_by(DirectionAnalysis.id.desc()).limit(1))  # fmt: skip
    audiences = [a.get("name", "") for a in latest or [] if a.get("name")] or list(brand.audience or [])
    description = "；".join(x for x in (brand.intro, f"公司：{brand.company}" if brand.company else None,
                                       f"官网：{brand.domain}" if brand.domain else None) if x) or None  # fmt: skip
    return BrandContext(brand.name, aliases, competitors, ws.industry if ws else None, description, audiences)


def kb_summary(s, brand_id: int, limit: int = KB_SUMMARY_CHARS) -> str:
    """知识库摘要：每份可用文档取标题与第一个切块的开头。"""
    rows = s.execute(
        select(KbDocument.title, KbChunk.content)
        .join(KbChunk, (KbChunk.document_id == KbDocument.id) & (KbChunk.chunk_index == 0))
        .where(KbDocument.brand_id == brand_id, KbDocument.status == "ready")
        .order_by(KbDocument.created_at)
    ).all()
    parts, size = [], 0
    for title, content in rows:
        piece = f"《{title}》{content[:300]}"
        if size + len(piece) > limit:
            break
        parts.append(piece)
        size += len(piece)
    return "\n".join(parts)


# ---- 方向分析（F-02） ------------------------------------------------------------------


def _clean_terms(values: list[str]) -> list[str]:
    out = []
    for v in values:
        v = v.strip().strip("「」\"'")
        if 2 <= len(v) <= 20 and v not in out:
            out.append(v)
    return out


def analyze_direction(workspace_id: int, brand_id: int, *, job_id: int | None, created_by: int | None) -> int:
    with workspace_session(workspace_id) as s:
        ctx = brand_context(s, brand_id)
        summary = kb_summary(s, brand_id)
    variables = {
        "brand_name": ctx.name, "aliases": "、".join(ctx.aliases), "industry": ctx.industry, "products": None,
        "competitors": "、".join(ctx.competitors), "description": ctx.description, "kb_summary": summary,
    }  # fmt: skip
    result = gateway.run("direction", variables, schema=DirectionOut, workspace_id=workspace_id,
                         ref=("brand", brand_id))  # fmt: skip
    data: DirectionOut = result.data  # type: ignore[assignment]
    audiences = [{**a.model_dump(), "keywords": _clean_terms(a.keywords)} for a in data.audiences]
    scenarios = [{**x.model_dump(), "keywords": _clean_terms(x.keywords)} for x in data.scenarios]
    with workspace_session(workspace_id) as s, s.begin():
        row = DirectionAnalysis(
            workspace_id=workspace_id, brand_id=brand_id, audiences=audiences, scenarios=scenarios,
            directions=[d.model_dump() for d in sorted(data.directions, key=lambda d: d.priority)],
            evidence=[e.model_dump() for e in data.evidence], search_count=result.tool_calls.get("web_search", 0),
            model=f"{result.provider}/{result.model}", prompt_version=result.prompt_version, job_id=job_id,
            created_by=created_by,
        )  # fmt: skip
        s.add(row)
        s.flush()
        return row.id


@dataclass
class KeywordsAdded:
    created: list[str]
    skipped: list[str]


def add_keywords(s, workspace_id: int, brand_id: int, items: list[tuple[str, str | None]]) -> KeywordsAdded:
    """一键转核心词：已存在的跳过（不改原分类）。"""
    out = KeywordsAdded([], [])
    seen: set[str] = set()
    for term, category in items:
        term = term.strip()
        if not term or term in seen:
            continue
        seen.add(term)
        stmt = insert(Keyword).values(workspace_id=workspace_id, brand_id=brand_id, term=term, category=category)
        new_id = s.scalar(stmt.on_conflict_do_nothing(index_elements=["brand_id", "term"]).returning(Keyword.id))
        (out.created if new_id else out.skipped).append(term)
    return out


# ---- 语义扩展（F-03） ------------------------------------------------------------------


@dataclass
class ExpandOutcome:
    created: int = 0
    duplicates: list[str] = field(default_factory=list)  # 与已有问题 / 候选重复而丢弃的
    dropped: int = 0  # 其它不合格（竞品对比却没登记竞品等）


def _brand_index(s, brand_id: int) -> Index:
    idx = Index()
    for text in s.scalars(select(Question.text).where(Question.brand_id == brand_id, Question.deleted_at.is_(None))):
        idx.add(text)
    for text in s.scalars(select(QuestionCandidate.text).where(QuestionCandidate.brand_id == brand_id)):
        idx.add(text)
    return idx


def expand_keyword(workspace_id: int, brand_id: int, keyword_id: int, count: int) -> ExpandOutcome:
    with workspace_session(workspace_id) as s:
        kw = s.get(Keyword, keyword_id)
        if kw is None or kw.brand_id != brand_id:
            raise LookupError("核心词不存在")
        term = kw.term
        ctx = brand_context(s, brand_id)
        existing = list(s.scalars(
            select(Question.text)
            .where(Question.keyword_id == keyword_id, Question.deleted_at.is_(None))
            .order_by(Question.id)
            .limit(60)
        ))  # fmt: skip
    variables = {
        "keyword": term, "count": count, "brand_name": ctx.name, "industry": ctx.industry,
        "audience": "、".join(ctx.audiences), "competitors": "、".join(ctx.competitors),
        "existing_questions": "\n".join(existing),
    }  # fmt: skip
    result = gateway.run("expand", variables, schema=ExpandOut, workspace_id=workspace_id, ref=("keyword", keyword_id))
    data: ExpandOut = result.data  # type: ignore[assignment]
    out = ExpandOutcome()
    with workspace_session(workspace_id) as s, s.begin():
        idx = _brand_index(s, brand_id)  # 调用期间别人可能也加了问题，写入前重新取
        for item in data.questions[: count * 2]:
            text = candidates.normalize(item.text)
            if item.category == "competitor_compare" and not ctx.competitors:
                out.dropped += 1
                continue
            if idx.match(text):
                out.duplicates.append(text)
                continue
            new_id = s.scalar(
                insert(QuestionCandidate)
                .values(
                    workspace_id=workspace_id,
                    brand_id=brand_id,
                    text=text,
                    origin="expand",
                    keyword_id=keyword_id,
                    category=item.category,
                    platforms=[],
                )  # fmt: skip
                .on_conflict_do_nothing(index_elements=["brand_id", "text"])
                .returning(QuestionCandidate.id)
            )
            if new_id:
                out.created += 1
                idx.add(text)
            else:
                out.duplicates.append(text)
    return out


# ---- 候选分类与层级建议（§3.5） -----------------------------------------------------------


@dataclass
class ClassifyOutcome:
    classified: int = 0
    failed_batches: int = 0


def classify_candidates(workspace_id: int, brand_id: int, beat: Callable[[], Any] = lambda: None) -> ClassifyOutcome:
    with workspace_session(workspace_id) as s:
        ctx = brand_context(s, brand_id)
        pending = s.execute(
            select(QuestionCandidate.id, QuestionCandidate.text)
            .where(
                QuestionCandidate.brand_id == brand_id,
                QuestionCandidate.status == "pending",
                QuestionCandidate.tier_suggestion.is_(None),
            )  # fmt: skip
            .order_by(QuestionCandidate.occurrence_count.desc(), QuestionCandidate.id)
            .limit(CLASSIFY_MAX)
        ).all()
    out = ClassifyOutcome()
    for start in range(0, len(pending), CLASSIFY_BATCH):
        batch = pending[start : start + CLASSIFY_BATCH]
        numbered = {n: cid for n, (cid, _) in enumerate(batch, 1)}  # 编号是序号，不暴露数据库 id
        variables = {
            "brand_name": ctx.name, "competitors": "、".join(ctx.competitors), "industry": ctx.industry,
            "questions": "\n".join(f"{n}. {text}" for n, (_, text) in enumerate(batch, 1)),
        }  # fmt: skip
        try:
            result = gateway.run("classify", variables, schema=ClassifyOut, workspace_id=workspace_id,
                                 ref=("brand", brand_id))  # fmt: skip
        except LLMError as exc:
            log.warning("classify_failed", brand_id=brand_id, error=str(exc))
            out.failed_batches += 1
            continue
        data: ClassifyOut = result.data  # type: ignore[assignment]
        with workspace_session(workspace_id) as s, s.begin():
            for item in data.items:
                cid = numbered.pop(item.id, None)  # 编号不在输入里、或重复出现的丢弃
                if cid is None:
                    continue
                s.execute(
                    update(QuestionCandidate).where(QuestionCandidate.id == cid).values(tier_suggestion=item.tier)
                )
                s.execute(update(QuestionCandidate).where(QuestionCandidate.id == cid,
                                                          QuestionCandidate.category.is_(None))
                          .values(category=item.category))  # fmt: skip
                out.classified += 1
        beat()
    return out
