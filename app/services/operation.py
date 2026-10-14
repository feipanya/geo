"""运营中心（E-05 – E-09，《管理端功能设计》§4.3）：每日一屏，按问题列出当天结果，展开看摘要、归因、建议与证据链。

- 摘要按规则生成，零成本（E-05）；单问题每天只有几条回答，环比一律按 7 日滚动并做显著性判定（《技术方案》§9.3）
- 建议 = 规则兜底 + 大模型补强（《开发执行方案》§6 M3 口径 2）：规则建议打开时现算、不落库，
  每条都有一个系统能执行的动作；大模型的建议在归因时预生成，存在 attribution_analysis.suggestions
- 一键动作 = 建「内容任务」（口径 1）：draft 文章、正文为空，带诊断上下文；同一个任务键只保留一条未完成的任务。
  执行时按 key 重算出这条建议再执行，不信任前端传来的动作与参数
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    AnswerBrandRanking,
    AnswerKeywordEval,
    AnswerReference,
    Article,
    ArticleUrl,
    Question,
    RawAnswer,
)
from app.services import analysis, metrics
from app.services.metrics import AE, Counts, Filters, answer_effective
from app.services.monitoring.ingest import load_matcher

TASK_SOURCES = ("operation_suggestion", "keyword_gap", "negative_keyword")
# 动作 → 按钮文字。task_* 建内容任务（M4 在任务上生成正文），link 只是跳转
ACTIONS = {
    "generate_rewrite": "生成改写版",
    "generate_enhanced": "生成强化版",
    "create_new": "创建新内容",
    "change_platform": "换平台投放",
    "adjust_title": "调整标题",
    "generate_counter": "生成应对内容",
}
SUGGESTION_TYPES = ("cited_no_brand", "weak_content", "no_content", "wrong_platform", "negative_coverage")
STATUS_ORDER = {"declined": 0, "negative_new": 1, "improved": 2, "stable": 3}


# ---- 每日列表 ---------------------------------------------------------------------


@dataclass
class DailyRow:
    question_id: int
    text: str
    tier: str
    day: Counts
    rolling: Counts  # 近 7 日（含当天）
    previous: Counts  # 前 7 日
    change: metrics.Change
    negative_new: bool
    status: str  # improved / declined / negative_new / stable


def daily(s: Session, brand_id: int, run_date: date, tiers: tuple[str, ...], workspace_id: int) -> list[DailyRow]:
    th = metrics.thresholds(workspace_id)
    day = metrics.aggregate(s, Filters(brand_id, run_date, run_date, tiers), ["question_id"])
    roll_f = Filters(brand_id, run_date - timedelta(days=6), run_date, tiers)
    roll = metrics.aggregate(s, roll_f, ["question_id"])
    prev = metrics.aggregate(s, roll_f.shifted(7), ["question_id"])
    before = metrics.aggregate(s, Filters(brand_id, run_date - timedelta(days=7), run_date - timedelta(days=1), tiers),
                               ["question_id"])  # fmt: skip
    qids = [k[0] for k, c in day.items() if c.n]
    if not qids:
        return []
    meta = {q.id: q for q in s.scalars(select(Question).where(Question.id.in_(qids)))}
    rows = []
    for qid in qids:
        c, r, p = day[(qid,)], roll.get((qid,), Counts()), prev.get((qid,), Counts())
        x1, n1 = r.rate("mention_rate")
        x2, n2 = p.rate("mention_rate")
        change = metrics.compare(x1, n1, x2, n2, th)
        negative_new = c.sentiment["negative"] > 0 and before.get((qid,), Counts()).sentiment["negative"] == 0
        status = (
            "declined" if change.direction == "down" else "negative_new" if negative_new
            else "improved" if change.direction == "up" else "stable"
        )  # fmt: skip
        q = meta[qid]
        rows.append(DailyRow(qid, q.text, q.tier, c, r, p, change, negative_new, status))
    rows.sort(key=lambda r: (STATUS_ORDER[r.status], (r.day.mentioned / r.day.n) if r.day.n else 0, r.question_id))
    return rows


# ---- 单个问题当天的回答（证据链 E-08） ---------------------------------------------------


@dataclass
class DayAnswer:
    id: int
    run_date: date
    platform_code: str
    mode: str
    mention_position: int | None
    sentiment: str | None
    is_corrected: bool
    quadrant: str
    screenshot_oss_key: str | None
    share_url: str | None
    completed_at: Any
    provider: str
    provider_version: str | None
    has_reasoning: bool
    llm_filled: list[str] | None
    own_cited: list[str] = field(default_factory=list)  # 被引用的我的内容（规范化 URL）
    own_found: list[str] = field(default_factory=list)  # 被搜到但没被引用的我的内容
    rankings: list[tuple[str, int | None]] = field(default_factory=list)
    negatives: list[tuple[str, str | None]] = field(default_factory=list)  # (负面词, 语境)
    keywords: list[str] = field(default_factory=list)


def day_answers(s: Session, brand_id: int, question_id: int, run_date: date) -> list[DayAnswer]:
    refs = analysis.ref_stats(run_date, run_date)
    quad = analysis.quadrant_case(refs.c.own_cited, refs.c.own, AE.mention_position).label("quadrant")
    rows = s.execute(
        select(AE.id, AE.run_date, AE.platform_code, AE.mode, AE.mention_position, AE.sentiment, AE.is_corrected,
               quad, RawAnswer.screenshot_oss_key, RawAnswer.share_url, RawAnswer.completed_at, RawAnswer.provider,
               RawAnswer.provider_version, RawAnswer.reasoning_text.is_not(None).label("has_reasoning"),
               RawAnswer.llm_filled, RawAnswer.search_keywords)
        .select_from(answer_effective)
        .join(RawAnswer, (RawAnswer.id == AE.id) & (RawAnswer.run_date == AE.run_date))
        .outerjoin(refs, (refs.c.answer_id == AE.id) & (refs.c.run_date == AE.run_date))
        .where(AE.brand_id == brand_id, AE.question_id == question_id, AE.run_date == run_date)
        .order_by(AE.platform_code)
    ).all()  # fmt: skip
    answers = {
        r.id: DayAnswer(
            id=r.id, run_date=r.run_date, platform_code=r.platform_code, mode=r.mode,
            mention_position=r.mention_position, sentiment=r.sentiment, is_corrected=bool(r.is_corrected),
            quadrant=r.quadrant, screenshot_oss_key=r.screenshot_oss_key, share_url=r.share_url,
            completed_at=r.completed_at, provider=r.provider, provider_version=r.provider_version,
            has_reasoning=bool(r.has_reasoning), llm_filled=r.llm_filled,
            keywords=[k.strip() for k in r.search_keywords or () if k and k.strip()],
        )
        for r in rows
    }  # fmt: skip
    if not answers:
        return []
    ids = list(answers)
    for aid, url, cited in s.execute(
        select(AnswerReference.answer_id, AnswerReference.url_normalized, AnswerReference.is_cited).where(
            AnswerReference.run_date == run_date,
            AnswerReference.answer_id.in_(ids),
            AnswerReference.owner_type == "own",
        )
    ):
        (answers[aid].own_cited if cited else answers[aid].own_found).append(url)
    for aid, name, rank in s.execute(
        select(AnswerBrandRanking.answer_id, AnswerBrandRanking.brand_name, AnswerBrandRanking.rank)
        .where(AnswerBrandRanking.run_date == run_date, AnswerBrandRanking.answer_id.in_(ids))
        .order_by(AnswerBrandRanking.rank.asc().nulls_last())
    ):
        answers[aid].rankings.append((name, rank))
    for aid, kw, ctx in s.execute(
        select(AnswerKeywordEval.answer_id, AnswerKeywordEval.keyword, AnswerKeywordEval.context).where(
            AnswerKeywordEval.run_date == run_date, AnswerKeywordEval.answer_id.in_(ids),
            AnswerKeywordEval.nature == "negative",
        )
    ):  # fmt: skip
        answers[aid].negatives.append((kw.strip(), ctx))
    return list(answers.values())


def summary(answers: list[DayAnswer], rolling: Counts, previous: Counts, change: metrics.Change,
            names: dict[str, str]) -> str:  # fmt: skip
    """规则摘要（E-05）：当天原始计数 + 7 日滚动对比 + 是否显著 + 哪些平台没提及。单问题不报百分比环比。"""
    if not answers:
        return "当天没有这个问题的有效回答。"
    n = len(answers)
    mentioned = [a for a in answers if a.mention_position is not None]
    parts = [f"{len({a.platform_code for a in answers})} 个平台检测 {n} 次，提及 {len(mentioned)} 次"]
    if mentioned:
        parts.append(f"平均排名 {sum(a.mention_position for a in mentioned) / len(mentioned):.1f}")
    x1, n1 = rolling.rate("mention_rate")
    x2, n2 = previous.rate("mention_rate")
    trend = f"近 7 日提及 {x1}/{n1}"
    if n2:
        trend += f"，前 7 日 {x2}/{n2}"
    verdict = {
        "significant": f"变化显著（{change.change_pp:+.1f} 个百分点）" if change.change_pp is not None else "变化显著",
        "within_noise": "变化在波动范围内",
        "insufficient_samples": "样本不足，暂不判断升降",
        "no_data": "前 7 日没有数据，无法对比",
    }[change.reason]
    text = "，".join(parts) + "。" + trend + "，" + verdict + "。"
    missing = [names.get(a.platform_code, a.platform_code) for a in answers if a.mention_position is None]
    if missing:
        text += "、".join(missing) + "未提及本品。"
    return text


# ---- 规则建议（E-07） --------------------------------------------------------------------


@dataclass
class Suggestion:
    key: str
    source: str  # rule / llm / rule+llm
    type: str
    text: str
    action: str  # ACTIONS 里的动作，或 view_keywords（跳转）
    payload: dict[str, Any]
    rationale: str | None = None  # 被大模型改写时保留的规则原文
    expected_impact: str | None = None

    @property
    def kind(self) -> str:
        return "link" if self.action == "view_keywords" else "task"

    @property
    def source_type(self) -> str:
        return "negative_keyword" if self.type == "negative_coverage" else "operation_suggestion"

    def task_key(self, question_id: int) -> str:
        if self.type == "negative_coverage":
            return negative_task_key(self.payload["keyword"])
        return f"operation_suggestion:{question_id}:{self.key}"


def negative_task_key(keyword: str) -> str:
    return f"negative_keyword:{keyword.strip().lower()}"


def gap_task_key(keyword: str) -> str:
    return f"keyword_gap:{keyword.strip().lower()}"


def rule_suggestions(s: Session, brand_id: int, answers: list[DayAnswer], names: dict[str, str]) -> list[Suggestion]:
    """按《管理端功能设计》§4.3 的诊断表：每条都对应一个系统能执行的动作；理想态不硬凑建议。"""
    label = lambda codes: "、".join(names.get(c, c) for c in codes)  # noqa: E731
    out: list[Suggestion] = []
    by_quad: dict[str, list[DayAnswer]] = defaultdict(list)
    for a in answers:
        by_quad[a.quadrant].append(a)
    urls = sorted({u for a in answers for u in a.own_cited + a.own_found})
    tracked = (
        dict(
            s.execute(
                select(ArticleUrl.url_normalized, ArticleUrl.id).where(
                    ArticleUrl.brand_id == brand_id, ArticleUrl.url_normalized.in_(urls)
                )
            ).all()
        )  # fmt: skip
        if urls
        else {}
    )

    def own_payload(items: list[DayAnswer], attr: str) -> dict[str, Any]:
        own = sorted({u for a in items for u in getattr(a, attr)})
        return {"platforms": sorted({a.platform_code for a in items}), "urls": own,
                "article_url_ids": sorted({tracked[u] for u in own if u in tracked})}  # fmt: skip

    if items := by_quad.get("cited_no_brand"):
        where = label(sorted({a.platform_code for a in items}))
        text = f"我的内容在{where}被引用，但回答没提品牌：改写，把品牌名放进关键判断句里"
        out.append(Suggestion("cited_no_brand", "rule", "cited_no_brand", text, "generate_rewrite",
                              own_payload(items, "own_cited")))  # fmt: skip
    if items := by_quad.get("found_not_cited"):
        where = label(sorted({a.platform_code for a in items}))
        text = f"我的内容在{where}被搜到但没被引用：说服力不足，把结论和数据前置"
        out.append(Suggestion("weak_content", "rule", "weak_content", text, "generate_enhanced",
                              own_payload(items, "own_found")))  # fmt: skip
    if items := by_quad.get("not_found"):
        kws: dict[str, int] = defaultdict(int)
        for a in items:
            for k in a.keywords:
                kws[k] += 1
        top = [k for k, _ in sorted(kws.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]
        hint = "按模型实际检索词「" + "」「".join(top) + "」补一篇" if top else "补一篇覆盖这个问题的内容"
        platforms = sorted({a.platform_code for a in items})
        out.append(Suggestion("no_content", "rule", "no_content", f"{label(platforms)}的信源里没有我的内容：{hint}",
                              "create_new", {"platforms": platforms, "target_keywords": top}))  # fmt: skip
        out.append(Suggestion("view_keywords", "rule", "no_content", "先看看模型把这个问题改写成了哪些检索词",
                              "view_keywords", {"platforms": platforms}))  # fmt: skip
    matcher = load_matcher(s, brand_id)
    rivals: dict[str, list[str]] = defaultdict(list)
    for a in answers:
        if a.mention_position is not None:
            continue
        top = next(((name, rank) for name, rank in a.rankings if rank == 1), None)
        if top and not matcher.classify(top[0])[0]:
            rivals[top[0].strip()].append(a.platform_code)
    for rival, platforms in sorted(rivals.items()):
        out.append(Suggestion(f"wrong_platform:{rival}", "rule", "wrong_platform",
                              f"{label(platforms)}把「{rival}」排第 1，本品没被提及：针对{label(platforms)}定向投放",
                              "create_new", {"platforms": sorted(platforms), "target_platform": sorted(platforms)[0],
                                             "rival": rival}))  # fmt: skip
    negatives: dict[str, dict] = {}
    for a in answers:
        for kw, ctx in a.negatives:
            item = negatives.setdefault(kw.lower(), {"keyword": kw, "platforms": set(), "contexts": []})
            item["platforms"].add(a.platform_code)
            if ctx and ctx not in item["contexts"]:
                item["contexts"].append(ctx)
    for key, item in sorted(negatives.items()):
        platforms = sorted(item["platforms"])
        out.append(Suggestion(f"negative_coverage:{key}", "rule", "negative_coverage",
                              f"负面评价「{item['keyword']}」出现在{label(platforms)}：生成正面内容覆盖这个认知",
                              "generate_counter", {"keyword": item["keyword"], "platforms": platforms,
                                                   "contexts": item["contexts"][:3]}))  # fmt: skip
    return out


def merge_llm(rules: list[Suggestion], llm: list[dict] | None) -> list[Suggestion]:
    """大模型建议补强规则建议：同类型的用模型文字替换规则文字（规则原文留作理由），其余追加。"""
    out = list(rules)
    for i, item in enumerate(llm or []):
        same = next((r for r in out if r.type == item["type"] and r.source == "rule" and r.kind == "task"), None)
        if same is not None:
            same.rationale, same.text, same.source = same.text, item["text"], "rule+llm"
            same.expected_impact = item.get("expected_impact")
            continue
        out.append(Suggestion(f"llm:{i}", "llm", item["type"], item["text"], item["action"], item.get("payload") or {},
                              expected_impact=item.get("expected_impact")))  # fmt: skip
    return out


# ---- 内容任务 ----------------------------------------------------------------------------


def open_tasks(s: Session, brand_id: int, keys: list[str]) -> dict[str, int]:
    """任务键 → 未完成内容任务的 id（用来在建议旁显示「已建任务」）。"""
    if not keys:
        return {}
    key = Article.source_ref["task_key"].astext
    rows = s.execute(
        select(key, Article.id).where(
            Article.brand_id == brand_id, Article.deleted_at.is_(None), Article.status == "draft", key.in_(keys)
        )
    ).all()
    return dict(rows)


def create_task(
    s: Session, *, workspace_id: int, brand_id: int, user_id: int | None, source_type: str, task_key: str,
    title: str, source_ref: dict[str, Any], target_question_id: int | None, target_keywords: list[str],
) -> tuple[Article, bool]:  # fmt: skip
    """建内容任务；同一任务键已有未完成的任务就直接返回它（唯一索引 uq_article_task_key 兜底并发）。"""
    existing = open_tasks(s, brand_id, [task_key]).get(task_key)
    if existing is not None:
        return s.get(Article, existing), False
    article = Article(
        workspace_id=workspace_id, brand_id=brand_id, title=title[:300], status="draft", source_type=source_type,
        source_ref={**source_ref, "task_key": task_key}, target_question_id=target_question_id,
        target_keywords=target_keywords or None, created_by=user_id,
    )  # fmt: skip
    try:
        with s.begin_nested():
            s.add(article)
            s.flush()
    except IntegrityError:  # 另一个请求刚建了同一个任务
        return s.get(Article, open_tasks(s, brand_id, [task_key])[task_key]), False
    return article, True


def task_title(action: str, subject: str) -> str:
    return f"【待生成】{ACTIONS.get(action, '内容任务')}：{subject}"
