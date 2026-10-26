"""运营中心（E-05 – E-09）、内容任务、检索词缺口一键建选题（E-03）、客户概览（D-03），《API 接口规范》§3、§5、§6。

一键动作的产物是「内容任务」：draft 文章、正文为空，带诊断上下文；M4 的文章生成在任务上生成正文。
"""

import uuid
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.admin.common import brand_or_404, platform_names, resolve_window, tier_param
from app.api.admin.monitoring import RateCompare, RateOut, WindowOut, rate_compare, rate_out
from app.api.deps import WorkspaceAccess, require
from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.storage import get_storage
from app.core.timeutil import biz_date, month_start, utcnow
from app.db.models import (
    Article,
    ArticleUrl,
    AttributionAnalysis,
    Brand,
    DailyCostSummary,
    Keyword,
    MonitorConfig,
    OwnedDomain,
    Question,
    Report,
)
from app.services import analysis, competition, jobs, metrics, operation
from app.services.metrics import Filters
from app.services.permissions import Perm
from app.tasks.analysis import regenerate_attribution

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}", tags=["operation"])
ws_router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}", tags=["operation"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanAct = Annotated[WorkspaceAccess, Depends(require(Perm.GENERATE_ARTICLE))]
BrandId = Annotated[int, Path(ge=1)]


def _run_date(access: WorkspaceAccess, brand_id: int, run_date: date | None) -> date:
    """默认看该品牌最近有数据的一天（通常是今天或昨天）。"""
    return run_date or metrics.latest_run_date(access.session, brand_id) or biz_date()


# ---- E-05 每日列表 ----------------------------------------------------------------


class DailyItem(BaseModel):
    question_id: int
    question: str
    tier: str
    day: RateOut  # 当天提及 x/n（单问题只看原始计数）
    avg_rank: float | None
    negative: int  # 当天负面情感的回答数
    rolling: RateCompare  # 近 7 日 vs 前 7 日，带显著性
    status: Literal["improved", "declined", "negative_new", "stable"]
    attribution: str | None  # succeeded / failed / skipped / None（还没生成）


class DailyOut(BaseModel):
    run_date: date
    latest_run_date: date | None
    items: list[DailyItem]
    counts: dict[str, int]  # 各状态的问题数


@router.get("/operation/daily")
def daily(
    access: CanView,
    brand_id: BrandId,
    run_date: date | None = None,
    tiers: str | None = Query(default=None, description="逗号分隔，默认核心 + 重要 + 长尾"),
) -> DailyOut:
    """问题列表 + 7 日滚动对比 + 状态标记。🔺🔻 只在显著变化时标（《技术方案》§9.3）。"""
    s = access.session
    brand_or_404(access, brand_id)
    day = _run_date(access, brand_id, run_date)
    rows = operation.daily(s, brand_id, day, tier_param(tiers), access.workspace_id)
    th = metrics.thresholds(access.workspace_id)
    attr = dict(
        s.execute(
            select(AttributionAnalysis.question_id, AttributionAnalysis.status).where(
                AttributionAnalysis.run_date == day, AttributionAnalysis.question_id.in_([r.question_id for r in rows])
            )
        ).all()
    ) if rows else {}  # fmt: skip
    counts: dict[str, int] = {k: 0 for k in operation.STATUS_ORDER}
    for r in rows:
        counts[r.status] += 1
    return DailyOut(
        run_date=day, latest_run_date=metrics.latest_run_date(s, brand_id), counts=counts,
        items=[
            DailyItem(
                question_id=r.question_id, question=r.text, tier=r.tier, day=rate_out(r.day, "mention_rate"),
                avg_rank=r.day.avg_rank, negative=r.day.sentiment["negative"],
                rolling=rate_compare(r.rolling, r.previous, "mention_rate", th), status=r.status,
                attribution=attr.get(r.question_id),
            )
            for r in rows
        ],
    )  # fmt: skip


# ---- E-05 / E-06 / E-07 / E-08 单个问题展开 ----------------------------------------------


class EvidenceItem(BaseModel):
    answer_id: int
    platform_code: str
    platform_name: str
    mode: str
    mention_position: int | None
    sentiment: str | None
    is_corrected: bool
    quadrant: str
    top_brands: list[str]  # 全量排名前 3
    own_cited: int
    own_found: int
    negatives: list[str]
    screenshot_url: str | None  # 10 分钟签名链接
    screenshot_status: Literal["ready", "pending", "none"]
    share_url: str | None
    completed_at: datetime | None
    provider: str
    provider_version: str | None
    has_reasoning: bool  # 深度思考模式才有推理链，归因置信度据此判断
    llm_filled: list[str] | None  # 本地模型补算的字段（B-04）


class EvidenceRef(BaseModel):
    index: int  # 归因输入里的信源编号（跨平台统一）
    title: str | None
    url: str
    domain: str
    owner_type: str | None
    platforms: list[str]  # 引用了它的平台代码


class AttributionOut(BaseModel):
    status: Literal["succeeded", "failed", "skipped"]
    competitor_reason: str | None
    gap_analysis: str | None
    gap_type: str | None
    confidence: str | None
    platform_specific: str | None
    has_reasoning: bool  # 当天有没有平台给出推理过程；没有时置信度一律为 low
    evidence: list[EvidenceRef]
    model: str | None
    prompt_version: str | None
    generated_at: datetime
    error: str | None
    suggestion_error: str | None  # 归因成功但建议调用失败：只显示规则建议


class SuggestionOut(BaseModel):
    key: str
    source: Literal["rule", "llm", "rule+llm"]
    type: str
    text: str
    rationale: str | None  # 被大模型改写时，规则给出的原文
    action: str
    action_label: str
    kind: Literal["task", "link"]  # task = 一键建内容任务；link = 跳转（如查看检索词）
    payload: dict[str, Any]
    expected_impact: str | None
    task_id: int | None  # 已有未完成的内容任务时给出，前端显示「已建任务」


class OperationDetail(BaseModel):
    question_id: int
    question: str
    tier: str
    run_date: date
    summary: str  # 规则生成，零成本
    day: RateOut
    rolling: RateCompare
    answers: list[EvidenceItem]
    attribution: AttributionOut | None
    suggestions: list[SuggestionOut]


def _question_or_404(access: WorkspaceAccess, brand_id: int, question_id: int) -> Question:
    q = access.session.get(Question, question_id)
    if q is None or q.brand_id != brand_id:
        raise NotFound()
    return q


def _context(access: WorkspaceAccess, brand_id: int, question_id: int, day: date):
    s = access.session
    answers = operation.day_answers(s, brand_id, question_id, day)
    names = platform_names(s)
    attr = s.scalar(
        select(AttributionAnalysis).where(
            AttributionAnalysis.run_date == day, AttributionAnalysis.question_id == question_id
        )
    )
    llm = attr.suggestions if attr is not None and attr.status == "succeeded" else None
    suggestions = operation.merge_llm(operation.rule_suggestions(s, brand_id, answers, names), llm)
    return answers, names, attr, suggestions


@router.get("/operation/daily/{question_id}")
def daily_detail(
    access: CanView, brand_id: BrandId, question_id: int = Path(ge=1), run_date: date | None = None
) -> OperationDetail:
    s = access.session
    brand_or_404(access, brand_id)
    q = _question_or_404(access, brand_id, question_id)
    day = _run_date(access, brand_id, run_date)
    answers, names, attr, suggestions = _context(access, brand_id, question_id, day)
    roll_f = Filters(brand_id, day - timedelta(days=6), day, (q.tier,), question_id=question_id)
    rolling, previous = metrics.total(s, roll_f), metrics.total(s, roll_f.shifted(7))
    th = metrics.thresholds(access.workspace_id)
    x1, n1 = rolling.rate("mention_rate")
    x2, n2 = previous.rate("mention_rate")
    change = metrics.compare(x1, n1, x2, n2, th)
    day_counts = metrics.total(s, Filters(brand_id, day, day, (q.tier,), question_id=question_id))
    tasks = operation.open_tasks(s, brand_id, [sg.task_key(question_id) for sg in suggestions if sg.kind == "task"])
    storage = get_storage()
    return OperationDetail(
        question_id=q.id, question=q.text, tier=q.tier, run_date=day,
        summary=operation.summary(answers, rolling, previous, change, names),
        day=rate_out(day_counts, "mention_rate"), rolling=rate_compare(rolling, previous, "mention_rate", th),
        answers=[_evidence(a, names, storage) for a in answers],
        attribution=_attribution_out(attr),
        suggestions=[
            SuggestionOut(
                key=sg.key, source=sg.source, type=sg.type, text=sg.text, rationale=sg.rationale, action=sg.action,
                action_label="查看检索词" if sg.kind == "link" else operation.ACTIONS.get(sg.action, sg.action),
                kind=sg.kind, payload=sg.payload, expected_impact=sg.expected_impact,
                task_id=tasks.get(sg.task_key(question_id)) if sg.kind == "task" else None,
            )
            for sg in suggestions
        ],
    )  # fmt: skip


def _evidence(a: operation.DayAnswer, names: dict[str, str], storage) -> EvidenceItem:
    key = a.screenshot_oss_key
    status = "pending" if key is None else ("none" if key == "" else "ready")
    return EvidenceItem(
        answer_id=a.id, platform_code=a.platform_code, platform_name=names.get(a.platform_code, a.platform_code),
        mode=a.mode, mention_position=a.mention_position, sentiment=a.sentiment, is_corrected=a.is_corrected,
        quadrant=a.quadrant, top_brands=[n for n, _ in a.rankings[:3]], own_cited=len(a.own_cited),
        own_found=len(a.own_found), negatives=sorted({k for k, _ in a.negatives}),
        screenshot_url=storage.signed_url(key) if status == "ready" else None, screenshot_status=status,
        share_url=a.share_url, completed_at=a.completed_at, provider=a.provider, provider_version=a.provider_version,
        has_reasoning=a.has_reasoning, llm_filled=a.llm_filled,
    )  # fmt: skip


def _attribution_out(attr: AttributionAnalysis | None) -> AttributionOut | None:
    if attr is None:
        return None
    detail = attr.detail or {}
    return AttributionOut(
        status=attr.status, competitor_reason=attr.competitor_reason, gap_analysis=attr.gap_analysis,
        gap_type=attr.gap_type, confidence=attr.confidence, platform_specific=detail.get("platform_specific"),
        has_reasoning=bool(detail.get("has_reasoning")),
        evidence=[EvidenceRef(**e) for e in detail.get("evidence", [])], model=attr.model,
        prompt_version=attr.prompt_version, generated_at=attr.updated_at, error=attr.error,
        suggestion_error=(detail.get("suggestion") or {}).get("error"),
    )  # fmt: skip


# ---- E-06 手动重新生成归因 ------------------------------------------------------------


class RegenerateIn(BaseModel):
    run_date: date
    question_id: int = Field(ge=1)


class JobOut(BaseModel):
    task_id: uuid.UUID  # GET /api/admin/tasks/{task_id} 查进度


@router.post("/operation/attributions/regenerate", status_code=202)
def regenerate(body: RegenerateIn, access: CanAct, brand_id: BrandId) -> JobOut:
    """单个问题强制重新归因（异步）。失败时保留原来成功的结果；每天的预生成是自动的，不需要手动触发。"""
    brand_or_404(access, brand_id)
    q = _question_or_404(access, brand_id, body.question_id)
    if q.tier != "core":
        raise Unprocessable("归因只做核心层问题")
    job = jobs.create("attribution_generate", workspace_id=access.workspace_id, created_by=access.user.id,
                      params={"brand_id": brand_id, "question_id": q.id, "run_date": str(body.run_date)})  # fmt: skip
    regenerate_attribution.delay(job.id, brand_id, q.id, str(body.run_date))
    return JobOut(task_id=job.public_id)


# ---- E-07 一键执行建议 ---------------------------------------------------------------


class ActionIn(BaseModel):
    run_date: date
    question_id: int = Field(ge=1)
    key: str = Field(min_length=1, max_length=200)


class TaskCreatedOut(BaseModel):
    article_id: int
    title: str
    created: bool  # False = 已有同一任务，直接返回它


@router.post("/operation/actions")
def act(body: ActionIn, access: CanAct, brand_id: BrandId) -> TaskCreatedOut:
    """按 key 重算出这条建议再执行：前端只传「执行哪条」，动作与参数一律以后端重算的结果为准。"""
    s = access.session
    brand_or_404(access, brand_id)
    q = _question_or_404(access, brand_id, body.question_id)
    _, _, _, suggestions = _context(access, brand_id, q.id, body.run_date)
    sg = next((x for x in suggestions if x.key == body.key), None)
    if sg is None:
        raise NotFound("这条建议已不存在（数据或校正变了），请刷新后重试")
    if sg.kind != "task":
        raise Unprocessable("这条建议是跳转，不需要执行")
    subject = f"负面评价「{sg.payload['keyword']}」" if sg.type == "negative_coverage" else q.text
    article, created = operation.create_task(
        s, workspace_id=access.workspace_id, brand_id=brand_id, user_id=access.user.id, source_type=sg.source_type,
        task_key=sg.task_key(q.id), title=operation.task_title(sg.action, subject),
        source_ref={"from": "operation_center", "run_date": str(body.run_date), "question_id": q.id,
                    "suggestion": {"key": sg.key, "type": sg.type, "action": sg.action, "text": sg.text,
                                   "rationale": sg.rationale, "source": sg.source}, **sg.payload},
        target_question_id=q.id, target_keywords=list(sg.payload.get("target_keywords") or []),
    )  # fmt: skip
    return TaskCreatedOut(article_id=article.id, title=article.title, created=created)


# ---- E-09 负面词一键转内容任务 -----------------------------------------------------------


class KeywordTaskIn(BaseModel):
    keyword: str = Field(min_length=1, max_length=100)
    days: int = Field(default=30, ge=1, le=90)


@router.post("/operation/negative-keywords/to-task")
def negative_to_task(body: KeywordTaskIn, access: CanAct, brand_id: BrandId) -> TaskCreatedOut:
    """带上负面词、相关问题、原文语境、这些回答里被引用的信源，直接成为内容任务的上下文。"""
    s = access.session
    brand_or_404(access, brand_id)
    start, end, _ = resolve_window(s, brand_id, None, body.days)
    evidence = competition.negative_keyword_evidence(s, Filters(brand_id, start, end), body.keyword)
    if not evidence:
        raise NotFound(f"近 {body.days} 天没有出现负面词「{body.keyword}」")
    qids = evidence["question_ids"]
    texts = dict(s.execute(select(Question.id, Question.text).where(Question.id.in_(qids))).all())
    article, created = operation.create_task(
        s, workspace_id=access.workspace_id, brand_id=brand_id, user_id=access.user.id, source_type="negative_keyword",
        task_key=operation.negative_task_key(body.keyword),
        title=operation.task_title("generate_counter", f"负面评价「{body.keyword.strip()}」"),
        source_ref={"from": "negative_keyword", "keyword": body.keyword.strip(), "window": [str(start), str(end)],
                    **evidence, "questions": [texts.get(q, "") for q in qids]},
        target_question_id=qids[0] if len(qids) == 1 else None, target_keywords=[],
    )  # fmt: skip
    return TaskCreatedOut(article_id=article.id, title=article.title, created=created)


# ---- E-03 检索词缺口一键建选题 -------------------------------------------------------------


@router.post("/search-keywords/to-task")
def keyword_to_task(body: KeywordTaskIn, access: CanAct, brand_id: BrandId) -> TaskCreatedOut:
    """以模型实际检索词为目标建内容任务。建好后它算「已有内容瞄准」，会从覆盖缺口清单里消失。"""
    s = access.session
    brand_or_404(access, brand_id)
    start, end, _ = resolve_window(s, brand_id, None, body.days)
    key = body.keyword.strip().lower()
    rows = [r for r in analysis.keyword_rows(s, Filters(brand_id, start, end)) if r.keyword == key]
    if not rows:
        raise NotFound(f"近 {body.days} 天模型没有用「{body.keyword}」检索过")
    qids = sorted({r.question_id for r in rows})
    texts = dict(s.execute(select(Question.id, Question.text).where(Question.id.in_(qids))).all())
    article, created = operation.create_task(
        s, workspace_id=access.workspace_id, brand_id=brand_id, user_id=access.user.id, source_type="keyword_gap",
        task_key=operation.gap_task_key(key), title=operation.task_title("create_new", f"覆盖检索词「{key}」"),
        source_ref={"from": "keyword_gap", "keyword": key, "window": [str(start), str(end)],
                    "occurrence": len(rows), "platforms": sorted({r.platform_code for r in rows}),
                    "question_ids": qids, "questions": [texts.get(q, "") for q in qids]},
        target_question_id=qids[0] if len(qids) == 1 else None, target_keywords=[key],
    )  # fmt: skip
    return TaskCreatedOut(article_id=article.id, title=article.title, created=created)


# ---- 内容任务列表 ---------------------------------------------------------------------


class ContentTaskOut(BaseModel):
    id: int
    title: str
    status: str
    source_type: str
    source_ref: dict[str, Any]
    target_question_id: int | None
    target_question: str | None
    target_keywords: list[str]
    generated: bool = False  # 已经生成过正文（M4）：前端把「生成」换成「打开编辑」
    created_at: datetime


@router.get("/content-tasks")
def content_tasks(
    access: CanView, brand_id: BrandId, status: Literal["draft", "all"] = "draft", limit: int = Query(200, ge=1, le=500)
) -> list[ContentTaskOut]:
    """一键动作产生的内容任务（M4 在这里接文章生成）。"""
    s = access.session
    brand_or_404(access, brand_id)
    q = select(Article).where(
        Article.brand_id == brand_id, Article.source_type.in_(operation.TASK_SOURCES), Article.deleted_at.is_(None)
    )
    if status == "draft":
        q = q.where(Article.status == "draft")
    rows = list(s.scalars(q.order_by(Article.created_at.desc(), Article.id.desc()).limit(limit)))
    qids = {a.target_question_id for a in rows if a.target_question_id}
    texts = dict(s.execute(select(Question.id, Question.text).where(Question.id.in_(qids))).all()) if qids else {}
    return [
        ContentTaskOut(
            id=a.id, title=a.title, status=a.status, source_type=a.source_type, source_ref=a.source_ref or {},
            target_question_id=a.target_question_id, target_question=texts.get(a.target_question_id),
            target_keywords=a.target_keywords or [], generated=bool(a.body), created_at=a.created_at,
        )
        for a in rows
    ]  # fmt: skip


@router.delete("/content-tasks/{article_id}", status_code=204)
def cancel_content_task(access: CanAct, brand_id: BrandId, article_id: int = Path(ge=1)) -> None:
    s = access.session
    brand_or_404(access, brand_id)
    a = s.get(Article, article_id)
    if a is None or a.brand_id != brand_id or a.deleted_at is not None or a.source_type not in operation.TASK_SOURCES:
        raise NotFound()
    if a.status != "draft":
        raise Conflict("任务已经开始生成或进入审核，不能直接取消")
    a.deleted_at = a.updated_at = utcnow()
    s.flush()


# ---- D-03 客户概览 + 七步引导 ---------------------------------------------------------------


class BrandSnapshot(BaseModel):
    brand_id: int
    brand_name: str
    latest_run_date: date | None
    mention_rate: RateCompare
    avg_rank: float | None


class Step(BaseModel):
    key: str
    title: str
    status: Literal["done", "todo", "later"]  # later = 对应功能还没上线（M4 / M5）
    detail: str
    route: str | None  # 前端跳转的路由名（品牌级页面）


class WorkspaceOverviewOut(BaseModel):
    workspace_id: int
    window: WindowOut
    keyword_count: int
    question_count: int
    questions_by_tier: dict[str, int]
    month_calls: int
    brands: list[BrandSnapshot]
    steps: list[Step]


@ws_router.get("/overview")
def workspace_overview(access: CanView, days: int = Query(default=7, ge=1, le=30)) -> WorkspaceOverviewOut:
    """单客户概览：数据卡片 + 七步闭环引导（知识库 → 方向 → 词库 → 监测 → 运营中心 → 发布回流 → 复盘）。"""
    s = access.session
    today = biz_date()
    brands = list(s.scalars(select(Brand).where(Brand.deleted_at.is_(None)).order_by(Brand.id)))
    by_tier = dict(
        s.execute(
            select(Question.tier, func.count())
            .where(Question.deleted_at.is_(None), Question.is_active)
            .group_by(Question.tier)
        ).all()
    )
    month_calls = s.scalar(
        select(func.coalesce(func.sum(DailyCostSummary.call_count), 0)).where(
            DailyCostSummary.source == "geo_api", DailyCostSummary.stat_date >= month_start(today)
        )
    )
    th = metrics.thresholds(access.workspace_id)
    snaps, latest_all = [], None
    for b in brands:
        start, end, latest = resolve_window(s, b.id, None, days)
        f = Filters(b.id, start, end)
        cur, prev = metrics.total(s, f), metrics.total(s, f.shifted(days))
        rate = rate_compare(cur, prev, "mention_rate", th)
        snaps.append(BrandSnapshot(brand_id=b.id, brand_name=b.name, latest_run_date=latest, mention_rate=rate,
                                   avg_rank=cur.avg_rank))  # fmt: skip
        latest_all = max(filter(None, (latest_all, latest)), default=None)
    owned = s.scalar(select(func.count()).select_from(OwnedDomain)) or 0
    active_configs = s.scalar(select(func.count()).select_from(MonitorConfig).where(MonitorConfig.is_active)) or 0
    tasks_7d = s.scalar(
        select(func.count()).select_from(Article).where(
            Article.source_type.in_(operation.TASK_SOURCES), Article.created_at >= utcnow() - timedelta(days=7)
        )
    ) or 0  # fmt: skip
    tracked = s.scalar(select(func.count()).select_from(ArticleUrl)) or 0
    last_report = s.scalar(select(func.max(Report.published_at)).where(Report.status == "published"))
    drafts = s.scalar(select(func.count()).select_from(Report).where(Report.status.in_(("draft", "reviewed")))) or 0
    questions = sum(by_tier.values())
    fresh = latest_all is not None and (today - latest_all).days <= 2
    steps = [
        Step(key="knowledge", title="① 客户知识库", status="done" if brands and owned else "todo", route="knowledge",
             detail=f"{len(brands)} 个品牌、{owned} 个自有域名" + ("" if owned else "；先补自有域名，四象限才有意义")),
        Step(key="direction", title="② 客户方向", status="later", route=None,
             detail="客群、场景与业务方向分析随 M4 上线"),
        Step(key="questions", title="③ 词库与问题", status="done" if questions and active_configs else "todo",
             route="questions", detail=f"{questions} 个在监测的问题，{active_configs} 份监测配置"),
        Step(key="monitoring", title="④ 监测运行", status="done" if fresh else "todo", route="dashboard",
             detail=f"最近一次结果 {latest_all}" if latest_all else "还没有检测结果"),
        Step(key="operation", title="⑤ 运营中心", status="done" if tasks_7d else "todo", route="operation",
             detail=f"近 7 天建了 {tasks_7d} 个内容任务" if tasks_7d else "近 7 天还没从诊断建过内容任务"),
        Step(key="tracking", title="⑥ 发布与回流追踪", status="done" if tracked else "todo", route="tracking",
             detail=f"{tracked} 篇文章在追踪" if tracked else "还没有登记已发布的文章"),
        Step(key="report", title="⑦ 复盘报告", status="done" if last_report else "todo", route="reports",
             detail=(f"最近一次发布 {biz_date(last_report)}" if last_report else "还没有发布过复盘报告")
             + (f"；{drafts} 份待审阅或待发布" if drafts else "")),
    ]  # fmt: skip
    return WorkspaceOverviewOut(
        workspace_id=access.workspace_id, window=WindowOut(start=today - timedelta(days=days - 1), end=today),
        keyword_count=s.scalar(select(func.count()).select_from(Keyword)) or 0, question_count=questions,
        questions_by_tier=by_tier, month_calls=int(month_calls or 0), brands=snaps, steps=steps,
    )  # fmt: skip
