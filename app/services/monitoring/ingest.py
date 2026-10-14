"""结果入库（B-15、B-16、C-01、C-02，《开发执行方案》§3.3）。

每条结果一个短事务：锁子任务行（FOR UPDATE）→ 已拉过就跳过 → 写 raw_answer 与四张子表、
成本记录、日汇总 → 标记子任务已拉取。回调与轮询并发拉同一子任务时，后到者看到 fetched_at
直接返回；uq_answer_subtask 唯一索引是最后一道兜底。
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.core.urlnorm import host_of, normalize_url
from app.db.models import (
    AnswerBrandRanking,
    AnswerKeywordEval,
    AnswerReference,
    AnswerVideo,
    Brand,
    BrandAlias,
    Competitor,
    CompetitorAlias,
    CostRecord,
    DailyCostSummary,
    ProviderSubtask,
    ProviderTask,
    RawAnswer,
)
from app.db.session import system_session
from app.providers.base import FailedSubtask, NormalizedAnswer
from app.services import candidates
from app.services.monitoring.sources import SourceClassifier

log = get_logger(__name__)


@dataclass(frozen=True)
class BrandMatcher:
    own: frozenset[str]
    competitors: frozenset[str]

    def classify(self, name: str) -> tuple[bool, bool]:
        key = name.strip().lower()
        return key in self.own, key in self.competitors


def load_matcher(s: Session, brand_id: int) -> BrandMatcher:
    brand = s.get(Brand, brand_id)
    own = {brand.name, *s.scalars(select(BrandAlias.alias).where(BrandAlias.brand_id == brand_id))}
    comp_ids = list(
        s.scalars(select(Competitor.id).where(Competitor.brand_id == brand_id, Competitor.deleted_at.is_(None)))
    )
    names = set(s.scalars(select(Competitor.name).where(Competitor.id.in_(comp_ids))))
    names |= set(s.scalars(select(CompetitorAlias.alias).where(CompetitorAlias.competitor_id.in_(comp_ids))))
    return BrandMatcher(frozenset(n.lower() for n in own), frozenset(n.lower() for n in names))


def normalize_references(
    answers: tuple[NormalizedAnswer, ...], resolver: Callable[[str], str | None] | None
) -> dict[str, str]:
    """事务外先算好全部 url_normalized：短链展开要发网络请求，不能在事务里做。"""
    urls = {r.url for a in answers for r in (a.references or ())}
    return {u: normalize_url(u, resolver) for u in urls}


@dataclass
class IngestOutcome:
    answer_id: int | None = None
    run_date: date | None = None
    duplicate: bool = False
    unknown_subtask: bool = False
    has_screenshot: bool = False


def ingest_answer(
    task_id: int,
    answer: NormalizedAnswer,
    normalized: dict[str, str],
    matcher: BrandMatcher,
    classifier: SourceClassifier,
) -> IngestOutcome:
    now = utcnow()
    with system_session() as s, s.begin():
        task = s.get(ProviderTask, task_id)
        sub = s.scalar(
            select(ProviderSubtask)
            .where(
                ProviderSubtask.provider_task_id == task_id,
                ProviderSubtask.question_id == answer.question_id,
                ProviderSubtask.platform_code == answer.platform_code,
            )
            .with_for_update()
        )
        if sub is None:
            log.warning("unexpected_subtask", task_id=task_id, question_id=answer.question_id,
                        platform=answer.platform_code)  # fmt: skip
            return IngestOutcome(unknown_subtask=True)
        if sub.fetched_at is not None:
            return IngestOutcome(duplicate=True)

        ra = RawAnswer(
            workspace_id=task.workspace_id, run_date=task.run_date, brand_id=task.brand_id,
            question_id=answer.question_id, provider_subtask_id=sub.id, provider=answer.provider,
            provider_version=answer.provider_version, platform_code=answer.platform_code, mode=sub.mode,
            region_code=answer.region_code, answer_text=answer.answer_text, reasoning_text=answer.reasoning_text,
            search_keywords=list(answer.search_keywords) if answer.search_keywords is not None else None,
            recommended_questions=(
                list(answer.recommended_questions) if answer.recommended_questions is not None else None
            ),
            mention_position=answer.mention_position, mention_context=answer.mention_context,
            sentiment=answer.sentiment, category_ranking=answer.category_ranking, share_url=answer.share_url,
            screenshot_oss_key=None if answer.screenshot_url else "",  # "" = 本条没有截图，不进转存队列
            cost=answer.cost, raw_response=answer.raw, completed_at=answer.completed_at,
        )  # fmt: skip
        s.add(ra)
        s.flush()
        _children(s, ra, answer, normalized, matcher, classifier)
        candidates.record(s, ra.workspace_id, ra.brand_id, ra.platform_code, ra.recommended_questions)  # B-20
        if answer.cost is not None:
            _record_cost(s, ra, answer)
        sub.fetched_at, sub.status, sub.provider_subtask_id = now, "completed", answer.provider_subtask_ref
        return IngestOutcome(answer_id=ra.id, run_date=ra.run_date, has_screenshot=bool(answer.screenshot_url))


def _children(
    s: Session,
    ra: RawAnswer,
    answer: NormalizedAnswer,
    normalized: dict[str, str],
    matcher: BrandMatcher,
    classifier: SourceClassifier,
) -> None:
    base = {"workspace_id": ra.workspace_id, "run_date": ra.run_date, "answer_id": ra.id}
    # 被引用信源与搜到信源由 provider 适配器合并成一个列表；同一规范化 URL 只落一行，被引用优先
    refs: dict[str, AnswerReference] = {}
    for r in answer.references or ():
        key = normalized.get(r.url) or normalize_url(r.url)
        existing = refs.get(key)
        if existing is not None:
            existing.is_cited = existing.is_cited or r.is_cited
            continue
        host = host_of(key)
        owner_type, article_id = classifier.classify(key, host)  # 信源三色（B-19）
        refs[key] = AnswerReference(
            **base, ref_index=r.index, title=r.title, url=r.url, url_normalized=key, domain=host,
            site=r.site, summary=r.summary, publish_time=r.publish_time, icon=r.icon, is_cited=r.is_cited,
            owner_type=owner_type, matched_article_id=article_id,
        )  # fmt: skip
    s.add_all(refs.values())
    for br in answer.brand_rankings or ():
        is_own, is_comp = matcher.classify(br.brand_name)
        s.add(AnswerBrandRanking(**base, brand_name=br.brand_name, rank=br.rank, is_own=is_own,
                                 is_known_competitor=is_comp))  # fmt: skip
    s.add_all(
        AnswerKeywordEval(**base, keyword=k.keyword, nature=k.nature, context=k.context)
        for k in answer.keyword_evals or ()
    )
    s.add_all(
        AnswerVideo(
            **base,
            video_platform=v.video_platform,
            video_id=v.video_id,
            title=v.title,
            url=v.url,
            cover=v.cover,
            author=v.author,
            duration=v.duration,
            position=v.position,
        )  # fmt: skip
        for v in answer.videos or ()
    )


def _record_cost(s: Session, ra: RawAnswer, answer: NormalizedAnswer) -> None:
    s.add(CostRecord(
        workspace_id=ra.workspace_id, run_date=ra.run_date, source="geo_api", provider=answer.provider,
        platform_code=ra.platform_code, mode=ra.mode, ref_type="raw_answer", ref_id=ra.id, amount=answer.cost,
    ))  # fmt: skip
    stmt = insert(DailyCostSummary).values(
        workspace_id=ra.workspace_id, stat_date=ra.run_date, source="geo_api", call_count=1,
        total_amount=answer.cost, updated_at=utcnow(),
    )  # fmt: skip
    s.execute(stmt.on_conflict_do_update(
        index_elements=["workspace_id", "stat_date", "source"],
        set_={
            "call_count": DailyCostSummary.call_count + 1,
            "total_amount": DailyCostSummary.total_amount + stmt.excluded.total_amount,
            "updated_at": utcnow(),
        },
    ))  # fmt: skip


def mark_failed_subtasks(task_id: int, failed: tuple[FailedSubtask, ...]) -> int:
    n = 0
    with system_session() as s, s.begin():
        for f in failed:
            sub = s.scalar(
                select(ProviderSubtask)
                .where(
                    ProviderSubtask.provider_task_id == task_id,
                    ProviderSubtask.question_id == f.question_id,
                    ProviderSubtask.platform_code == f.platform_code,
                    ProviderSubtask.fetched_at.is_(None),
                )
                .with_for_update()
            )
            if sub is not None and sub.status != "failed":
                sub.status, sub.error_message, sub.provider_subtask_id = (
                    "failed",
                    f.error[:2000],
                    f.provider_subtask_ref,
                )
                n += 1
    return n


@dataclass
class TaskProgress:
    total: int
    fetched: int
    failed: int

    @property
    def settled(self) -> bool:
        return self.fetched + self.failed >= self.total


def task_progress(s: Session, task_id: int) -> TaskProgress:
    rows = s.execute(
        select(ProviderSubtask.status, func.count())
        .where(ProviderSubtask.provider_task_id == task_id)
        .group_by(ProviderSubtask.status)
    ).all()
    counts = dict(rows)
    return TaskProgress(total=sum(counts.values()), fetched=counts.get("completed", 0), failed=counts.get("failed", 0))
