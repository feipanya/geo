"""能力降级补算（B-04，《Prompt 设计规范》§3.9，《技术方案》§6 原则 2）。

Provider 在 capabilities() 里声明不提供提及位置 / 情感时，这几列入库为 None；入库后用本地大模型
（answer_fill）补算写回 raw_answer，llm_filled 记下补了哪几个字段。
- 只补「当前 Provider 声明缺失」的字段；Provider 本来就给的字段一律不动（它给的 None 就是「没提及」）
- 人工校正照样优先（answer_effective 视图），补算值只是原始层的判定
- 回答正文为空，或缺的只有情感而 Provider 判定没提及时，不调用模型，直接按「没提及」写
- 调用失败的行 llm_filled 保持 NULL：归因生成前、每日兜底（generate-attributions）会再补
- 同一条回答用锁互斥：回调与轮询可能同时拉取同一任务
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select, update

from app.core.locks import try_lock
from app.core.logging import get_logger
from app.db.models import Brand, BrandAlias, ProviderSubtask, Question, RawAnswer
from app.db.session import system_session
from app.llm import gateway
from app.llm.base import LLMError
from app.llm.schemas.attribution import AnswerFillOut
from app.providers import get_provider
from app.services import alerts

log = get_logger(__name__)
FILLABLE = ("mention_position", "mention_context", "sentiment")
PARALLEL = 4  # Worker 里是 gevent 协程；一次补一批回答时并发调用
LOCK_TTL = 600


def missing_fields() -> tuple[str, ...]:
    """当前 Provider 声明不提供的判定字段（为空 = 不需要补算）。"""
    caps = get_provider().capabilities().answer_fields
    return tuple(f for f in FILLABLE if f not in caps)


@dataclass
class FillReport:
    filled: int = 0
    failed: int = 0
    busy: int = 0  # 别的 Worker 正在补


def _pending(where) -> list[tuple[int, date]]:
    with system_session() as s:
        return [
            (r.id, r.run_date)
            for r in s.execute(
                select(RawAnswer.id, RawAnswer.run_date).where(
                    RawAnswer.provider == get_provider().name, RawAnswer.llm_filled.is_(None), *where
                )
            )
        ]


def _fill_many(items: list[tuple[int, date]], fields: tuple[str, ...]) -> FillReport:
    report = FillReport()
    if not items or not fields:
        return report
    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        for outcome in pool.map(lambda item: fill_answer(*item, fields), items):
            if outcome == "filled":
                report.filled += 1
            elif outcome == "failed":
                report.failed += 1
            elif outcome == "busy":
                report.busy += 1
    return report


def fill_task(task_id: int) -> FillReport:
    """一个检测任务拉取完后补算（在收尾之前，保证收尾触发的归因用的是补算后的判定）。"""
    fields = missing_fields()
    if not fields:
        return FillReport()
    with system_session() as s:
        workspace_id = s.scalar(select(ProviderSubtask.workspace_id).where(ProviderSubtask.provider_task_id == task_id))
        sub_ids = list(s.scalars(select(ProviderSubtask.id).where(ProviderSubtask.provider_task_id == task_id)))
    report = _fill_many(_pending([RawAnswer.provider_subtask_id.in_(sub_ids)]) if sub_ids else [], fields)
    if report.failed:
        alerts.raise_alert(
            "task_failure", alerts.Level.MEDIUM, f"本地模型补算失败 {report.failed} 条",
            "这些回答的提及 / 情感暂按未判定处理，归因生成前与每日兜底会重试。检查大模型密钥与路由（llm-smoke）",
            workspace_id=workspace_id,
        )  # fmt: skip
    return report


def fill_missing(run_date: date, *, brand_id: int | None = None, question_id: int | None = None) -> FillReport:
    """补齐某天（可限定品牌 / 问题）所有还没补算的回答。"""
    fields = missing_fields()
    if not fields:
        return FillReport()
    where = [RawAnswer.run_date == run_date]
    if brand_id is not None:
        where.append(RawAnswer.brand_id == brand_id)
    if question_id is not None:
        where.append(RawAnswer.question_id == question_id)
    return _fill_many(_pending(where), fields)


def unfilled(run_date: date, question_id: int) -> int:
    """某问题当天还没补算的回答数；不需要补算时恒为 0。"""
    if not missing_fields():
        return 0
    return len(_pending([RawAnswer.run_date == run_date, RawAnswer.question_id == question_id]))


def fill_answer(answer_id: int, run_date: date, fields: tuple[str, ...]) -> str:
    """filled / failed / busy / done（已补过）。"""
    with try_lock(f"fill:{answer_id}:{run_date}", LOCK_TTL) as got:
        if not got:
            return "busy"
        with system_session() as s:
            ra = s.get(RawAnswer, (answer_id, run_date))
            if ra is None or ra.llm_filled is not None:
                return "done"
            brand = s.get(Brand, ra.brand_id)
            aliases = list(s.scalars(select(BrandAlias.alias).where(BrandAlias.brand_id == ra.brand_id)))
            question = s.scalar(select(Question.text).where(Question.id == ra.question_id))
            text, workspace_id = (ra.answer_text or "").strip(), ra.workspace_id
            provided_mention = ra.mention_position
        values: dict[str, object] = dict.fromkeys(fields)
        need_call = bool(text) and ("mention_position" in fields or provided_mention is not None)
        if need_call:
            try:
                result = gateway.run(
                    "answer_fill", {"question": question, "brand_name": brand.name, "brand_aliases": "、".join(aliases),
                                    "answer_text": text},
                    schema=AnswerFillOut, workspace_id=workspace_id, ref=("raw_answer", answer_id),
                )  # fmt: skip
            except LLMError as exc:
                log.warning("answer_fill_failed", answer_id=answer_id, error=str(exc))
                return "failed"
            data = result.data.model_dump()
            mentioned = data["mention_position"] is not None if "mention_position" in fields else True
            values = {f: (data[f] if mentioned else None) for f in fields}
        with system_session() as s, s.begin():
            s.execute(
                update(RawAnswer)
                .where(RawAnswer.id == answer_id, RawAnswer.run_date == run_date, RawAnswer.llm_filled.is_(None))
                .values(**values, llm_filled=list(fields))
            )
        return "filled"
