"""竞品归因预生成（E-06）与大模型补强建议（《开发执行方案》§6 M3 口径 2、3，《Prompt 设计规范》§3.1、§3.2）。

- 只做核心层；每个问题每天一次调用，把当天各平台的回答合在一起，信源跨平台统一编号
- 当天所有平台都把本品排第一（以人工校正后的有效判定为准）的问题跳过，记 skipped
- 各平台都没有推理过程时，不管模型怎么答，置信度一律记 low；evidence_refs 超出编号范围的丢弃
- 归因成功后接着调 suggestion，逐条校验后存进 suggestions；建议失败不影响归因，运营中心照样有规则建议
- 调用失败记 failed + 原因；重跑跳过 succeeded / skipped、只重试 failed；手动重新生成（force）失败时
  保留原来成功的结果
- 能力降级（B-04）下，某问题当天还有回答没补算完时先补；补不上就暂缓（不写行），留给每日兜底
- 并发：同一问题 × 天用锁互斥（检测收尾、每日兜底、手动重新生成可能撞在一起）；
  读输入、写结果都是短事务，调用模型期间不持有数据库连接
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.locks import try_lock
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db.models import (
    AnswerReference,
    ArticleUrl,
    AttributionAnalysis,
    Brand,
    BrandAlias,
    Competitor,
    PlatformDict,
    ProviderTask,
    Question,
    RawAnswer,
)
from app.db.session import system_session
from app.llm import gateway
from app.llm.base import LLMError
from app.llm.schemas.attribution import AttributionOut, SuggestionsOut
from app.services import operation
from app.services.monitoring import judgments

log = get_logger(__name__)
TIER = "core"
FINAL = ("completed", "partial_completed", "failed", "dead")
LOCK_TTL = 1800  # 两次调用、各自可能重试并切备用模型
MAX_SUGGESTIONS = 3
MAX_CITATIONS = 40
MAX_UNCITED = 20
MAX_ARTICLES = 20
PER_ANSWER_TEXT = 3000  # 每个平台的回答与推理各取前 3000 字，避免第一个平台占满整个输入
MODE_LABEL = {"search": "联网搜索", "reasoning_search": "深度思考 + 联网搜索"}
OWNER_LABEL = {"own": "我的内容", "competitor": "竞品内容"}
QUADRANT_LABEL = {
    "ideal": "我的内容被引用，且提及本品",
    "cited_no_brand": "我的内容被引用，但没提本品",
    "found_not_cited": "我的内容被搜到，但没被引用",
    "not_found": "我的内容没被搜到",
}


@dataclass
class Outcome:
    status: str  # succeeded / failed / skipped / exists / locked / no_data / waiting_fill
    error: str | None = None


@dataclass
class Report:
    counts: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def add(self, outcome: Outcome) -> None:
        self.counts[outcome.status] += 1


# ---- 触发 --------------------------------------------------------------------------


def ready_after(task_id: int) -> tuple[int, date] | None:
    """一个核心层检测任务收尾后：该品牌当天的核心层任务全部到终态，就返回 (brand_id, run_date)。"""
    with system_session() as s:
        task = s.get(ProviderTask, task_id)
        if task is None or task.tier != TIER or task.status not in FINAL:
            return None
        open_tasks = s.scalar(
            select(ProviderTask.id).where(
                ProviderTask.brand_id == task.brand_id, ProviderTask.run_date == task.run_date,
                ProviderTask.tier == TIER, ProviderTask.status.not_in(FINAL),
            ).limit(1)
        )  # fmt: skip
        return None if open_tasks else (task.brand_id, task.run_date)


def brands_with_answers(run_date: date) -> list[int]:
    with system_session() as s:
        return list(
            s.scalars(
                select(RawAnswer.brand_id)
                .distinct()
                .join(Question, Question.id == RawAnswer.question_id)
                .where(RawAnswer.run_date == run_date, Question.tier == TIER)
                .order_by(RawAnswer.brand_id)
            )
        )


def generate_for_brand(brand_id: int, run_date: date) -> Report:
    """一个品牌当天的全部核心层问题。幂等：已成功或已跳过的不再调用。"""
    with system_session() as s:
        qids = list(
            s.scalars(
                select(RawAnswer.question_id).distinct()
                .join(Question, Question.id == RawAnswer.question_id)
                .where(RawAnswer.brand_id == brand_id, RawAnswer.run_date == run_date, Question.tier == TIER,
                       Question.deleted_at.is_(None))
                .order_by(RawAnswer.question_id)
            )
        )  # fmt: skip
    report = Report()
    for qid in qids:
        report.add(generate_question(brand_id, qid, run_date))
    log.info("attribution_batch", brand_id=brand_id, run_date=str(run_date), **report.counts)
    return report


# ---- 单个问题 ----------------------------------------------------------------------


def generate_question(brand_id: int, question_id: int, run_date: date, *, force: bool = False) -> Outcome:
    with try_lock(f"attribution:{question_id}:{run_date}", LOCK_TTL) as got:
        if not got:
            return Outcome("locked")
        return _generate(brand_id, question_id, run_date, force)


def _generate(brand_id: int, question_id: int, run_date: date, force: bool) -> Outcome:
    with system_session() as s:
        existing = s.scalar(
            select(AttributionAnalysis.status).where(
                AttributionAnalysis.question_id == question_id, AttributionAnalysis.run_date == run_date
            )
        )
    if existing in ("succeeded", "skipped") and not force:
        return Outcome("exists")
    if judgments.unfilled(run_date, question_id):
        judgments.fill_missing(run_date, question_id=question_id)
        if judgments.unfilled(run_date, question_id):
            return Outcome("waiting_fill")
    with system_session() as s:
        ctx = _context(s, brand_id, question_id, run_date)
    if ctx is None:
        return Outcome("no_data")
    if all(a.mention_position == 1 for a in ctx.answers):
        _save(ctx, {"status": "skipped", "detail": {"reason": "all_first", "platforms": ctx.platforms}})
        return Outcome("skipped")
    try:
        attr = gateway.run("attribution", ctx.attribution_vars(), schema=AttributionOut,
                           workspace_id=ctx.workspace_id, ref=("question", question_id))  # fmt: skip
    except LLMError as exc:
        error = f"{exc.code}: {exc}"[:2000]
        _save(ctx, {"status": "failed", "error": error}, keep_succeeded=True)
        return Outcome("failed", error)
    data: AttributionOut = attr.data  # type: ignore[assignment]
    refs = list(dict.fromkeys(i for i in data.evidence_refs if 1 <= i <= len(ctx.citations)))
    confidence = data.confidence if ctx.has_reasoning else "low"
    detail: dict[str, Any] = {
        "platform_specific": data.platform_specific, "evidence_refs": refs,
        "evidence": [ctx.citations[i - 1] for i in refs], "has_reasoning": ctx.has_reasoning,
        "platforms": ctx.platforms, "model_confidence": data.confidence, "fallback_used": attr.fallback_used,
    }  # fmt: skip
    runs = [attr]
    suggestions = None
    try:
        sg = gateway.run("suggestion", ctx.suggestion_vars(data), schema=SuggestionsOut,
                         workspace_id=ctx.workspace_id, ref=("question", question_id))  # fmt: skip
        runs.append(sg)
        suggestions = validate_suggestions(sg.data, ctx)  # type: ignore[arg-type]
        detail["suggestion"] = {"model": sg.model, "prompt_version": sg.prompt_version}
    except LLMError as exc:
        detail["suggestion"] = {"error": f"{exc.code}: {exc}"[:500]}
    costs = [r.cost for r in runs if r.cost is not None]
    _save(ctx, {
        "status": "succeeded", "competitor_reason": data.competitor_reason, "gap_analysis": data.gap_analysis,
        "gap_type": data.gap_type, "confidence": confidence, "suggestions": suggestions, "detail": detail,
        "model": attr.model, "prompt_version": attr.prompt_version,
        "input_tokens": sum(r.input_tokens for r in runs), "output_tokens": sum(r.output_tokens for r in runs),
        "cost": sum(costs, Decimal(0)) if costs else None,
    })  # fmt: skip
    return Outcome("succeeded")


def validate_suggestions(out: SuggestionsOut, ctx: "Context") -> list[dict[str, Any]]:
    """动作与类型由 Schema 的枚举约束；这里校验引用：文章必须是本品已登记的、平台必须已启用。最多 3 条。"""
    items = []
    for item in out.suggestions[:MAX_SUGGESTIONS]:
        payload = item.payload.model_dump()
        if payload["article_url_id"] not in ctx.article_ids:
            payload["article_url_id"] = None
        if payload["target_platform"] not in ctx.enabled_platforms:
            payload["target_platform"] = None
        payload["target_keywords"] = [k.strip() for k in payload["target_keywords"] if k and k.strip()][:5]
        items.append({"type": item.type, "text": item.text.strip(), "action": item.action, "payload": payload,
                      "expected_impact": item.expected_impact})  # fmt: skip
    return items


_COLUMNS = ("status", "competitor_reason", "gap_analysis", "gap_type", "confidence", "suggestions", "detail", "error",
            "model", "prompt_version", "input_tokens", "output_tokens", "cost")  # fmt: skip


def _save(ctx: "Context", values: dict[str, Any], *, keep_succeeded: bool = False) -> None:
    """整行覆盖（没给的列清空），避免上一次失败的错误信息残留在成功的结果上。"""
    row = dict.fromkeys(_COLUMNS) | values
    now = utcnow()
    stmt = insert(AttributionAnalysis).values(
        workspace_id=ctx.workspace_id, run_date=ctx.run_date, question_id=ctx.question_id, **row, updated_at=now
    )
    set_ = {c: stmt.excluded[c] for c in _COLUMNS} | {"updated_at": now}
    where = AttributionAnalysis.status != "succeeded" if keep_succeeded else None
    with system_session() as s, s.begin():
        s.execute(stmt.on_conflict_do_update(index_elements=["workspace_id", "run_date", "question_id"], set_=set_,
                                             where=where))  # fmt: skip


# ---- 输入 ---------------------------------------------------------------------------


@dataclass
class Context:
    workspace_id: int
    brand_id: int
    question_id: int
    run_date: date
    question: str
    brand_name: str
    aliases: list[str]
    competitors: list[str]
    names: dict[str, str]
    answers: list[operation.DayAnswer]
    texts: dict[int, tuple[str | None, str | None, str | None]]  # answer_id → (正文, 推理, 提及语境)
    citations: list[dict[str, Any]]  # 跨平台统一编号，evidence 的来源
    uncited: list[dict[str, Any]]
    articles: list[tuple[int, str | None, str]]
    enabled_platforms: set[str]
    rules: list[operation.Suggestion]

    @property
    def has_reasoning(self) -> bool:
        return any(a.has_reasoning for a in self.answers)

    @property
    def platforms(self) -> list[str]:
        return sorted({a.platform_code for a in self.answers})

    @property
    def article_ids(self) -> set[int]:
        return {a[0] for a in self.articles}

    def name(self, code: str) -> str:
        return self.names.get(code, code)

    def attribution_vars(self) -> dict[str, Any]:
        return {
            "question": self.question, "brand_name": self.brand_name, "brand_aliases": "、".join(self.aliases),
            "competitors": "、".join(self.competitors), "platform_answers": self._platform_answers(),
            "citations": "\n".join(self._ref_line(c, numbered=True) for c in self.citations),
            "uncited_references": "\n".join(self._ref_line(c, numbered=False) for c in self.uncited),
        }  # fmt: skip

    def suggestion_vars(self, attr: AttributionOut) -> dict[str, Any]:
        keywords = list(dict.fromkeys(k for a in self.answers for k in a.keywords))
        attribution = f"竞品原因：{attr.competitor_reason}\n差距类型：{attr.gap_type}\n差距分析：{attr.gap_analysis}"
        if attr.platform_specific:
            attribution += f"\n平台倾向：{attr.platform_specific}"
        quadrant = []
        for a in self.answers:
            seen = f"提及本品（第 {a.mention_position} 位）" if a.mention_position else "未提及本品"
            top = next((n for n, r in a.rankings if r == 1), None)
            line = f"{self.name(a.platform_code)}：{QUADRANT_LABEL.get(a.quadrant, a.quadrant)}；{seen}"
            quadrant.append(line + (f"；排第 1 的是「{top}」" if top and not a.mention_position else ""))
        return {
            "question": self.question, "attribution": attribution, "quadrant": "\n".join(quadrant),
            "search_keywords": "、".join(keywords[:20]),
            "existing_articles": "\n".join(f"#{i} {t or '（无标题）'}（{u}）" for i, t, u in self.articles),
            "rule_suggestions": "\n".join(f"- [{r.type}] {r.text}" for r in self.rules if r.kind == "task"),
            "platforms": "、".join(f"{c}（{self.name(c)}）" for c in sorted(self.enabled_platforms)),
            "_keywords": keywords,  # 模板不用；Mock 据此给出带检索词的建议
        }  # fmt: skip

    def _platform_answers(self) -> str:
        parts = []
        for a in sorted(self.answers, key=lambda x: (self.name(x.platform_code), x.mode)):
            text, reasoning, context = self.texts.get(a.id, (None, None, None))
            lines = [f"## {self.name(a.platform_code)} · {MODE_LABEL.get(a.mode, a.mode)}"]
            if a.mention_position:
                lines.append(f"本品：第 {a.mention_position} 位" + (f"（{context.strip()}）" if context else ""))
            else:
                lines.append("本品：未提及")
            if a.rankings:
                lines.append("品牌排名：" + "、".join(f"{r or '-'} {n}" for n, r in a.rankings[:10]))
            if a.negatives:
                lines.append("负面评价：" + "、".join(sorted({k for k, _ in a.negatives})))
            if a.keywords:
                lines.append("检索词：" + "、".join(a.keywords[:10]))
            if reasoning:
                lines.append("模型推理过程：\n" + _clip(reasoning))
            lines.append("回答原文：\n" + (_clip(text) if text else "（无）"))
            parts.append("\n".join(lines))
        return "\n\n".join(parts)

    def _ref_line(self, c: dict[str, Any], *, numbered: bool) -> str:
        head = f"[{c['index']}]" if numbered else "-"
        verb = "引用" if numbered else "搜到"
        where = "、".join(self.name(p) for p in c["platforms"])
        owner = OWNER_LABEL.get(c["owner_type"], "第三方")
        return f"{head} {c['title'] or '（无标题）'}｜{c['domain']}｜{owner}｜{where} {verb}"


def _clip(text: str) -> str:
    text = text.strip()
    return text if len(text) <= PER_ANSWER_TEXT else text[:PER_ANSWER_TEXT] + "……（截断）"


def _context(s: Session, brand_id: int, question_id: int, run_date: date) -> Context | None:
    answers = operation.day_answers(s, brand_id, question_id, run_date)
    if not answers:
        return None
    brand = s.get(Brand, brand_id)
    question = s.get(Question, question_id)
    ids = [a.id for a in answers]
    texts = {
        r.id: (r.answer_text, r.reasoning_text, r.mention_context)
        for r in s.execute(
            select(RawAnswer.id, RawAnswer.answer_text, RawAnswer.reasoning_text, RawAnswer.mention_context).where(
                RawAnswer.run_date == run_date, RawAnswer.id.in_(ids)
            )
        )
    }
    platform_of = {a.id: a.platform_code for a in answers}
    refs: dict[str, dict[str, Any]] = {}
    for r in s.execute(
        select(AnswerReference.answer_id, AnswerReference.url, AnswerReference.url_normalized, AnswerReference.title,
               AnswerReference.domain, AnswerReference.owner_type, AnswerReference.is_cited)
        .where(AnswerReference.run_date == run_date, AnswerReference.answer_id.in_(ids))
        .order_by(AnswerReference.answer_id, AnswerReference.ref_index.asc().nulls_last(), AnswerReference.id)
    ):  # fmt: skip
        item = refs.setdefault(r.url_normalized, {"title": r.title, "url": r.url, "domain": r.domain,
                                                  "owner_type": r.owner_type, "cited": [], "found": []})  # fmt: skip
        item["title"] = item["title"] or r.title
        (item["cited"] if r.is_cited else item["found"]).append(platform_of[r.answer_id])
    cited = sorted((v for v in refs.values() if v["cited"]), key=lambda v: -len(set(v["cited"])))[:MAX_CITATIONS]
    uncited = [v for v in refs.values() if not v["cited"]][:MAX_UNCITED]
    citations = [
        {"index": i, "title": v["title"], "url": v["url"], "domain": v["domain"], "owner_type": v["owner_type"],
         "platforms": sorted(set(v["cited"]))}
        for i, v in enumerate(cited, start=1)
    ]  # fmt: skip
    uncited_items = [
        {"title": v["title"], "url": v["url"], "domain": v["domain"], "owner_type": v["owner_type"],
         "platforms": sorted(set(v["found"]))}
        for v in uncited
    ]  # fmt: skip
    own_urls = {u for a in answers for u in a.own_cited + a.own_found}
    articles_q = select(ArticleUrl.id, ArticleUrl.title, ArticleUrl.url, ArticleUrl.url_normalized).where(
        ArticleUrl.brand_id == brand_id
    )
    rows = list(s.execute(articles_q.order_by(ArticleUrl.created_at.desc(), ArticleUrl.id.desc()).limit(200)))
    rows.sort(key=lambda r: r.url_normalized not in own_urls)  # 当天被搜到 / 引用的排前面
    names = dict(s.execute(select(PlatformDict.code, PlatformDict.name)).all())
    aliases = s.scalars(select(BrandAlias.alias).where(BrandAlias.brand_id == brand_id).order_by(BrandAlias.id))
    competitors = s.scalars(
        select(Competitor.name).where(Competitor.brand_id == brand_id, Competitor.deleted_at.is_(None))
        .order_by(Competitor.id)
    )  # fmt: skip
    return Context(
        workspace_id=brand.workspace_id, brand_id=brand_id, question_id=question_id, run_date=run_date,
        question=question.text, brand_name=brand.name, aliases=list(aliases), competitors=list(competitors),
        names=names, answers=answers, texts=texts, citations=citations, uncited=uncited_items,
        articles=[(r.id, r.title, r.url) for r in rows[:MAX_ARTICLES]],
        enabled_platforms=set(s.scalars(select(PlatformDict.code).where(PlatformDict.is_enabled))),
        rules=operation.rule_suggestions(s, brand_id, answers, names),
    )  # fmt: skip
