"""从库里重建一次提交的 MonitorBatch（提交、拉结果都要用；MockProvider 靠它保持无状态）。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Brand, BrandAlias, MonitorConfig, ProviderSubtask, ProviderTask, Question
from app.providers.base import BatchQuestion, MonitorBatch


def callback_url() -> str | None:
    settings = get_settings()
    if not (settings.public_base_url and settings.callback_secret):
        return None
    return f"{settings.public_base_url.rstrip('/')}/hook/mlzs/{settings.callback_secret.get_secret_value()}"


def build_batch(s: Session, task: ProviderTask) -> MonitorBatch:
    subtasks = s.scalars(select(ProviderSubtask).where(ProviderSubtask.provider_task_id == task.id)).all()
    question_ids = sorted({st.question_id for st in subtasks})
    platforms = tuple(sorted({st.platform_code for st in subtasks}))
    questions = {q.id: q for q in s.scalars(select(Question).where(Question.id.in_(question_ids)))}
    brand = s.get(Brand, task.brand_id)
    aliases = tuple(s.scalars(select(BrandAlias.alias).where(BrandAlias.brand_id == task.brand_id)))
    cfg = s.scalar(
        select(MonitorConfig).where(MonitorConfig.brand_id == task.brand_id, MonitorConfig.tier == task.tier)
    )
    regions = {questions[qid].region_code for qid in question_ids}
    return MonitorBatch(
        consumer_task_id=task.consumer_task_id,
        workspace_id=task.workspace_id,
        brand_id=task.brand_id,
        brand_name=brand.name,
        brand_aliases=aliases,
        run_date=task.run_date,
        mode=subtasks[0].mode,
        region_code=regions.pop() if len(regions) == 1 else None,
        screenshot=cfg.screenshot if cfg else 1,
        questions=tuple(BatchQuestion(qid, questions[qid].text) for qid in question_ids),
        platform_codes=platforms,
        callback_url=callback_url(),
    )
