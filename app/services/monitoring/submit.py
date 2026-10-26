"""提交（B-12 – B-14、C-05，《开发执行方案》§3.3 – §3.5）。

外部调用期间不持有数据库事务：短事务读 → 释放 → 调 API → 短事务写（《部署与运维方案》§3.1）。

错误处理：
- 参数错误 / 超限：是代码 bug，不重试，任务 failed，告警
- 鉴权失效 / 余额不足：暂停该 provider 的全部提交，critical 告警
- 供应商内部错误：留在 pending，由轮询周期按指数退避重新投递，超过上限转 dead
- 超时：跨境超时 ≠ 失败。记 submit_timeout，下次先按 consumerTaskId 查，查到就补记；
  供应商不支持查询时转人工确认，绝不盲目重提（B-13）
"""

import time
from datetime import timedelta
from enum import StrEnum

from sqlalchemy import select, update

from app.config import get_settings
from app.core.logging import get_logger, log_external_call
from app.core.ratelimit import provider_limiter
from app.core.timeutil import utcnow
from app.db.models import ProviderTask
from app.db.session import system_session
from app.providers import get_provider
from app.providers.base import (
    ProviderAuthError,
    ProviderBalanceError,
    ProviderError,
    ProviderLimitError,
    ProviderParamError,
    ProviderTaskRef,
    ProviderTimeout,
)
from app.services import alerts, settings_store
from app.services.monitoring.batches import build_batch

log = get_logger(__name__)
TASK_TIMEOUT = timedelta(minutes=30)  # 提交后 30 分钟仍无结果 → 超时兜底（B-11）
MAX_SUBMIT_RETRIES = 5


class Outcome(StrEnum):
    SUBMITTED = "submitted"
    RECOVERED = "recovered"  # 超时后按 consumerTaskId 查到，已补记
    PAUSED = "paused"
    RATE_LIMITED = "rate_limited"
    RETRY_LATER = "retry_later"
    FAILED = "failed"
    DEAD = "dead"
    SKIPPED = "skipped"  # 状态已变化（并发或重复投递）


def backoff(retry_count: int) -> timedelta:
    """1、2、4、8、16 分钟。"""
    return timedelta(minutes=2 ** max(retry_count - 1, 0))


def pause_submission(reason: str, *, auto_resume: bool) -> None:
    settings_store.put(
        settings_store.SUBMISSION_PAUSED,
        {"reason": reason, "since": utcnow().isoformat(), "auto_resume": auto_resume},
        "检测提交已暂停：鉴权失效需人工恢复，余额不足在余额恢复后自动解除",
    )


def submit_task(task_id: int) -> Outcome:
    provider = get_provider()
    if settings_store.get(settings_store.SUBMISSION_PAUSED):
        return Outcome.PAUSED
    # 认领：只有一个进程能把 pending 改成 submitting，防止立即投递与轮询重复提交
    with system_session() as s, s.begin():
        claimed = s.execute(
            update(ProviderTask)
            .where(ProviderTask.id == task_id, ProviderTask.status == "pending")
            .values(status="submitting", updated_at=utcnow())
            .returning(ProviderTask.id)
        ).scalar()
        if claimed is None:
            return Outcome.SKIPPED
        task = s.get(ProviderTask, task_id)
        batch = build_batch(s, task)
        timed_out_before = task.error_code == "submit_timeout"

    caps = provider.capabilities()
    if timed_out_before:
        if not caps.lookup_by_consumer_task_id:
            _mark_failed(
                task_id, "submit_timeout_unverifiable", "提交超时且供应商不支持按 consumerTaskId 查询，需人工确认"
            )
            alerts.raise_alert(
                "task_failure", alerts.Level.HIGH, f"任务 {batch.consumer_task_id} 提交超时，需人工确认",
                "供应商不支持按 consumerTaskId 查询；请对照供应商后台与每日对账确认是否已扣费，再决定是否重提",
                workspace_id=batch.workspace_id,
            )  # fmt: skip
            return Outcome.FAILED
        found = provider.find_by_consumer_task_id(batch.consumer_task_id)
        if found is not None:
            _mark_submitted(task_id, found)
            return Outcome.RECOVERED

    if not provider_limiter(provider.name, get_settings().provider_qps, get_settings().redis_url).acquire(timeout=20):
        _release(task_id)  # 退回 pending，下个轮询周期再投递
        return Outcome.RATE_LIMITED

    started = time.monotonic()
    try:
        ref = provider.submit(batch)
    except ProviderError as exc:
        log_external_call(
            target="provider", endpoint="submit", status=exc.code, ref=batch.consumer_task_id,
            latency_ms=int((time.monotonic() - started) * 1000),
        )  # fmt: skip
        return _handle_error(task_id, batch.workspace_id, batch.consumer_task_id, exc)
    log_external_call(
        target="provider", endpoint="submit", status="ok", ref=batch.consumer_task_id,
        latency_ms=int((time.monotonic() - started) * 1000),
    )  # fmt: skip
    _mark_submitted(task_id, ref)
    return Outcome.SUBMITTED


def _release(task_id: int) -> None:
    with system_session() as s, s.begin():
        s.execute(
            update(ProviderTask)
            .where(ProviderTask.id == task_id, ProviderTask.status == "submitting")
            .values(status="pending", updated_at=utcnow())
        )


def _mark_submitted(task_id: int, ref: ProviderTaskRef) -> None:
    now = utcnow()
    with system_session() as s, s.begin():
        task = s.get(ProviderTask, task_id, with_for_update=True)
        task.provider_task_id = ref.provider_task_id
        task.status = "submitted"
        task.submitted_at = now
        task.timeout_at = now + TASK_TIMEOUT
        task.error_code = task.error_message = None
        task.updated_at = now


def _mark_failed(task_id: int, code: str, message: str, status: str = "failed") -> None:
    with system_session() as s, s.begin():
        task = s.get(ProviderTask, task_id, with_for_update=True)
        task.status, task.error_code, task.error_message = status, code, message[:2000]
        task.updated_at = utcnow()


def _handle_error(task_id: int, workspace_id: int, consumer_task_id: str, exc: ProviderError) -> Outcome:
    if isinstance(exc, ProviderAuthError | ProviderBalanceError):
        pause_submission(exc.code, auto_resume=isinstance(exc, ProviderBalanceError))
        _record_retry(task_id, exc, keep_pending=True)
        alerts.raise_alert(
            "balance_low" if isinstance(exc, ProviderBalanceError) else "task_failure", alerts.Level.CRITICAL,
            "检测提交已全部暂停：" + ("余额不足" if isinstance(exc, ProviderBalanceError) else "供应商鉴权失效"),
            f"{exc}（任务 {consumer_task_id}）。处置见《运维手册》§3.3 / §3.1",
        )  # fmt: skip
        return Outcome.PAUSED
    if isinstance(exc, ProviderParamError | ProviderLimitError):
        _mark_failed(task_id, exc.code, str(exc))
        alerts.raise_alert(
            "task_failure", alerts.Level.HIGH, f"任务 {consumer_task_id} 被供应商拒绝（{exc.code}）",
            f"{exc}。这是代码问题（参数或切批），不会自动重试", workspace_id=workspace_id,
        )  # fmt: skip
        return Outcome.FAILED
    if isinstance(exc, ProviderTimeout):
        _record_retry(task_id, exc, keep_pending=True, code="submit_timeout")
        return Outcome.RETRY_LATER
    retries = _record_retry(task_id, exc, keep_pending=True)
    if retries >= MAX_SUBMIT_RETRIES:
        _mark_failed(task_id, exc.code, f"重试 {retries} 次仍失败：{exc}", status="dead")
        alerts.raise_alert(
            "task_failure", alerts.Level.HIGH, f"任务 {consumer_task_id} 多次重试失败，已转 dead",
            str(exc), workspace_id=workspace_id,
        )  # fmt: skip
        return Outcome.DEAD
    return Outcome.RETRY_LATER


def _record_retry(task_id: int, exc: ProviderError, *, keep_pending: bool, code: str | None = None) -> int:
    with system_session() as s, s.begin():
        task = s.get(ProviderTask, task_id, with_for_update=True)
        task.retry_count += 1
        task.error_code = code or exc.code
        task.error_message = str(exc)[:2000]
        if keep_pending:
            task.status = "pending"
        task.updated_at = utcnow()
        return task.retry_count


STALE_CLAIM = timedelta(minutes=5)


def reset_stale_claims() -> int:
    """认领后进程崩溃留下的 submitting：不知道请求是否已到达供应商，按"提交超时"处理，下次先查再重提。"""
    with system_session() as s, s.begin():
        return s.execute(
            update(ProviderTask)
            .where(ProviderTask.status == "submitting", ProviderTask.updated_at < utcnow() - STALE_CLAIM)
            .values(
                status="pending",
                error_code="submit_timeout",
                error_message="提交中断（进程崩溃或重启）",
                updated_at=utcnow(),
            )
        ).rowcount


def due_for_submit(limit: int = 200) -> list[int]:
    """轮询周期要（重新）投递的 pending 任务：从没提交过的，或退避时间已过的。"""
    now = utcnow()
    with system_session() as s:
        rows = s.execute(
            select(ProviderTask.id, ProviderTask.retry_count, ProviderTask.updated_at)
            .where(ProviderTask.status == "pending")
            .order_by(ProviderTask.id)
            .limit(limit * 2)
        ).all()
    return [tid for tid, retries, updated in rows if retries == 0 or updated + backoff(retries) <= now][:limit]
