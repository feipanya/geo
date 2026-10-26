"""运营中心的大模型任务（E-06）：薄壳，逻辑在 services/attribution。"""

from datetime import date

from app.services import attribution, jobs
from app.tasks.celery_app import celery


def after_settle(task_id: int, status: str) -> None:
    """检测任务到终态后调用：核心层全部收尾就投递当天的归因预生成。"""
    if status in attribution.FINAL and (ready := attribution.ready_after(task_id)):
        generate_attributions.delay(ready[0], str(ready[1]))


@celery.task(name="analysis.generate_attributions")
def generate_attributions(brand_id: int, run_date: str) -> dict[str, int]:
    return dict(attribution.generate_for_brand(brand_id, date.fromisoformat(run_date)).counts)


@celery.task(name="analysis.regenerate_attribution")
def regenerate_attribution(job_id: int, brand_id: int, question_id: int, run_date: str) -> str:
    """运营中心「重新生成」：单个问题、强制重来；失败时保留原来成功的结果。"""
    jobs.mark_running(job_id)
    try:
        outcome = attribution.generate_question(brand_id, question_id, date.fromisoformat(run_date), force=True)
    except Exception as exc:
        jobs.fail(job_id, f"{type(exc).__name__}: {exc}")
        raise
    if outcome.status == "locked":
        jobs.fail(job_id, "这个问题的归因正在生成中，稍后刷新查看")
    elif outcome.status == "failed":
        jobs.fail(job_id, outcome.error or "大模型调用失败")
    elif outcome.status in ("no_data", "waiting_fill"):
        jobs.fail(job_id, "当天没有可用的回答" if outcome.status == "no_data" else "还有回答没补算完提及判定，稍后再试")
    else:
        jobs.finish(job_id, {"outcome": outcome.status})
    return outcome.status
