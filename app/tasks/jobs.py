"""Celery 任务：薄壳，逻辑在 services（《开发执行方案》§1.2）。"""

from app.core.logging import get_logger
from app.services import audit, finance, jobs
from app.tasks.celery_app import celery

log = get_logger(__name__)


@celery.task(name="jobs.sweep_stale")
def sweep_stale() -> int:
    return jobs.sweep_stale()


@celery.task(name="jobs.measure_price")
def measure_price(job_id: int, platforms: list[str], modes: list[str], user_id: int | None, email: str | None) -> None:
    """单价实测（H-11）：每个（平台, 模式）跑一条样本，按实际扣费更新单价表。会产生真实费用。"""
    jobs.mark_running(job_id)
    try:
        results = finance.measure_prices(platforms, modes, beat=lambda: jobs.beat(job_id))
    except Exception as exc:  # noqa: BLE001  失败记在任务上，页面能看到原因
        log.exception("measure_price_failed", job_id=job_id)
        jobs.fail(job_id, f"{type(exc).__name__}: {exc}")
        return
    measured = [{"platform": m.platform_code, "mode": m.mode,
                 "price": None if m.unit_price is None else str(m.unit_price)} for m in results]  # fmt: skip
    audit.record(audit.Action.CONFIG_CHANGE, audit.Actor(user_id=user_id, email=email), object_type="price_table",
                 detail={"measured": measured})  # fmt: skip
    jobs.finish(job_id, {"measured": measured})


@celery.task(name="jobs.purge_workspace")
def purge_workspace(job_id: int, workspace_id: int, user_id: int | None, email: str | None) -> None:
    """客户数据删除（H-20，M6）：系统级任务。删完做零残留扫描，没通过就失败、客户不改成已归档（可重跑）。"""
    from app.services import data_purge

    jobs.mark_running(job_id)
    try:
        result = data_purge.run(workspace_id, audit.Actor(user_id=user_id, email=email), beat=lambda: jobs.beat(job_id))
    except data_purge.PurgeError as exc:
        jobs.fail(job_id, str(exc))
        return
    except Exception as exc:
        jobs.fail(job_id, f"{type(exc).__name__}: {exc}")
        raise
    jobs.finish(job_id, result)
