"""检测管道的 Celery 任务：薄壳，逻辑在 services/monitoring。

计划任务只负责投递 poll_cycle（每 3 分钟）与入队；真正的提交、轮询、拉取都在 Worker 里执行。
"""

from datetime import date

from app.services.monitoring import polling, screenshots, submit
from app.tasks.analysis import after_settle
from app.tasks.celery_app import celery


def dispatch_retry(task_id: int, action: str) -> None:
    """polling.retry_task 的结果交给 Worker：已提交的重新轮询拉取，未提交的沿用原 ID 重提。"""
    if action == "repoll":
        poll.delay(task_id)
    elif action == "resubmit":
        submit_task.delay(task_id)


def dispatch_screenshots(items: list[tuple[int, object]]) -> None:
    for answer_id, run_date in items:
        transfer_screenshot.delay(answer_id, str(run_date))


@celery.task(name="monitor.submit")
def submit_task(task_id: int) -> str:
    return submit.submit_task(task_id).value


@celery.task(name="monitor.poll_cycle")
def poll_cycle() -> dict[str, int]:
    report = polling.plan_cycle()
    for task_id in report.to_submit:
        submit_task.delay(task_id)
    for task_id in report.to_poll:
        poll.delay(task_id)
    return {"submit": len(report.to_submit), "poll": len(report.to_poll), "overdue": report.overdue}


@celery.task(name="monitor.poll")
def poll(task_id: int) -> str:
    outcome = polling.poll_task(task_id)
    dispatch_screenshots(outcome.screenshots)
    after_settle(task_id, outcome.status)
    return outcome.status


@celery.task(name="monitor.fetch")
def fetch(task_id: int) -> str:
    outcome = polling.fetch_task(task_id)
    dispatch_screenshots(outcome.screenshots)
    after_settle(task_id, outcome.status)
    return outcome.status


@celery.task(name="monitor.transfer_screenshot", autoretry_for=(Exception,), retry_backoff=60, max_retries=3)
def transfer_screenshot(answer_id: int, run_date: str) -> bool:
    return screenshots.transfer(answer_id, date.fromisoformat(run_date))
