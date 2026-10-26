"""轮询与拉取（B-09、B-11、H-09，《开发执行方案》§3.3）。

跨境部署下 3 分钟轮询是主路径，回调只是加速：回调全部丢失时，系统照样能拿全结果。

状态机：
  submitted ──poll──▶ processing ──final──▶ 拉取 ──▶ completed / partial_completed / failed
  超过 timeout_at 仍未完成 ──▶ timeout（下一轮强制重查一次）──仍未完成──▶ dead + 告警
"""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, or_, select

from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db.models import ProviderSubtask, ProviderTask, RawAnswer
from app.db.session import system_session
from app.providers import get_provider
from app.providers.base import ProviderError, ProviderTaskRef, TaskStatus
from app.services import alerts
from app.services.monitoring import ingest, judgments, sources
from app.services.monitoring.batches import build_batch
from app.services.monitoring.submit import due_for_submit, reset_stale_claims

log = get_logger(__name__)
POLL_INTERVAL = timedelta(minutes=3)
POLLABLE = ("submitted", "processing", "timeout")


@dataclass
class CycleReport:
    to_submit: list[int] = field(default_factory=list)
    to_poll: list[int] = field(default_factory=list)
    stale_claims_reset: int = 0
    overdue: int = 0


def plan_cycle(limit: int = 200) -> CycleReport:
    now = utcnow()
    report = CycleReport(stale_claims_reset=reset_stale_claims(), to_submit=due_for_submit(limit))
    with system_session() as s:
        report.to_poll = list(
            s.scalars(
                select(ProviderTask.id)
                .where(
                    ProviderTask.status.in_(POLLABLE),
                    or_(ProviderTask.last_polled_at.is_(None), ProviderTask.last_polled_at < now - POLL_INTERVAL),
                )
                .order_by(ProviderTask.submitted_at)
                .limit(limit)
            )
        )
        report.overdue = (
            s.scalar(
                select(func.count())
                .select_from(ProviderTask)
                .where(ProviderTask.status.in_(POLLABLE), ProviderTask.timeout_at < now)
            )
            or 0
        )
    threshold = alerts.threshold("pending_timeout").get("count", 10)
    if report.overdue >= threshold:
        alerts.raise_alert(
            "pending_timeout", alerts.Level.HIGH, f"{report.overdue} 个检测任务超时未完成",
            "跨境回调丢失或供应商处理变慢的直接信号。排查见《运维手册》§3.1",
        )  # fmt: skip
    return report


@dataclass
class PollOutcome:
    status: str
    ingested: int = 0
    duplicates: int = 0
    failed_subtasks: int = 0
    llm_filled: int = 0
    screenshots: list[tuple[int, object]] = field(default_factory=list)  # (answer_id, run_date)


def poll_task(task_id: int) -> PollOutcome:
    with system_session() as s:
        task = s.get(ProviderTask, task_id)
        if task is None or task.status not in POLLABLE or not task.provider_task_id:
            return PollOutcome(status="skipped")
        ref = ProviderTaskRef(task.provider_task_id, task.consumer_task_id)
        was_timeout, timeout_at, workspace_id = task.status == "timeout", task.timeout_at, task.workspace_id
    provider = get_provider()
    try:
        state = provider.poll(ref)
    except ProviderError as exc:
        _touch(task_id, error=f"{exc.code}: {exc}")
        return PollOutcome(status="poll_error")

    now = utcnow()
    if not state.status.is_final:
        if timeout_at and timeout_at < now:
            if was_timeout:
                _set_status(task_id, "dead", "timeout", "提交 30 分钟后仍未完成，强制重查后依旧未完成")
                alerts.raise_alert(
                    "task_failure", alerts.Level.HIGH, f"任务 {ref.consumer_task_id} 超时转 dead",
                    "可用 `python -m app.cli retry-task --id` 重新轮询拉取（不会重复提交）",
                    workspace_id=workspace_id,
                )  # fmt: skip
                return PollOutcome(status="dead")
            _set_status(task_id, "timeout")  # 下一轮强制重查一次
            return PollOutcome(status="timeout")
        _set_status(task_id, "processing")
        return PollOutcome(status="processing")
    if state.status is TaskStatus.FAILED:
        _set_status(task_id, "failed", "provider_failed", "供应商返回任务失败")
        alerts.raise_alert(
            "task_failure", alerts.Level.HIGH, f"任务 {ref.consumer_task_id} 在供应商侧失败", str(state.raw)[:500],
            workspace_id=workspace_id,
        )  # fmt: skip
        return PollOutcome(status="failed")
    return fetch_task(task_id)


def fetch_task(task_id: int, resolver=None) -> PollOutcome:
    """拉取并入库全部已完成的子任务；回调与轮询都走这里，重复调用安全。"""
    with system_session() as s:
        task = s.get(ProviderTask, task_id)
        if task is None or not task.provider_task_id or task.status in ("completed", "partial_completed", "dead"):
            return PollOutcome(status="skipped")
        ref = ProviderTaskRef(task.provider_task_id, task.consumer_task_id)
        batch = build_batch(s, task)
        matcher = ingest.load_matcher(s, task.brand_id)
        classifier = sources.load_classifier(s, task.brand_id)
        workspace_id = task.workspace_id
    result = get_provider().fetch(ref, batch)
    normalized = ingest.normalize_references(result.answers, resolver or short_link_resolver())

    outcome = PollOutcome(status="fetching")
    for answer in result.answers:
        r = ingest.ingest_answer(task_id, answer, normalized, matcher, classifier)
        outcome.duplicates += int(r.duplicate)
        if r.answer_id is not None:
            outcome.ingested += 1
            if r.has_screenshot:
                outcome.screenshots.append((r.answer_id, r.run_date))
    outcome.failed_subtasks = ingest.mark_failed_subtasks(task_id, result.failed)
    # 能力降级（B-04）：收尾之前补算，收尾后触发的归因用的就是补算后的判定
    outcome.llm_filled = judgments.fill_task(task_id).filled
    outcome.status = _finalize(task_id, ref.consumer_task_id, workspace_id)
    return outcome


def _finalize(task_id: int, consumer_task_id: str, workspace_id: int) -> str:
    with system_session() as s, s.begin():
        task = s.get(ProviderTask, task_id, with_for_update=True)
        progress = ingest.task_progress(s, task_id)
        if not progress.settled:
            task.status, task.last_polled_at, task.updated_at = "processing", utcnow(), utcnow()
            return "processing"
        actual = s.scalar(
            select(func.coalesce(func.sum(RawAnswer.cost), 0))
            .join(ProviderSubtask, ProviderSubtask.id == RawAnswer.provider_subtask_id)
            .where(ProviderSubtask.provider_task_id == task_id, RawAnswer.run_date == task.run_date)
        )
        task.actual_cost = Decimal(actual)
        task.completed_at = task.last_polled_at = task.updated_at = utcnow()
        if progress.failed == 0:
            task.status = "completed"
        elif progress.fetched == 0:
            task.status, task.error_code = "failed", "all_subtasks_failed"
        else:
            task.status = "partial_completed"
        status = task.status
    if status != "completed":
        alerts.raise_alert(
            "task_failure", alerts.Level.MEDIUM, f"任务 {consumer_task_id} {progress.failed} 个子任务失败",
            f"已入库 {progress.fetched}/{progress.total}。是否补跑由人工决定（手动补跑走 -m{{n}}）",
            workspace_id=workspace_id,
        )  # fmt: skip
    return status


def _touch(task_id: int, error: str | None = None) -> None:
    with system_session() as s, s.begin():
        task = s.get(ProviderTask, task_id)
        task.last_polled_at = task.updated_at = utcnow()
        if error:
            task.error_message = error[:2000]


def _set_status(task_id: int, status: str, code: str | None = None, message: str | None = None) -> None:
    with system_session() as s, s.begin():
        task = s.get(ProviderTask, task_id)
        task.status = status
        task.last_polled_at = task.updated_at = utcnow()
        if code:
            task.error_code, task.error_message = code, message


def short_link_resolver(*, resolver=None, transport=None):
    """短链展开（B-18）：safe_fetch.resolve_redirects——每一跳都校验是公网地址（M6 加固：原来直接跟随跳转，
    短链跳到内网或云厂商元数据地址时服务器会照着去请求），3 秒超时，进程内缓存。失败或不合规返回 None（保留原链接）。"""
    from app.core import safe_fetch

    cache: dict[str, str | None] = {}

    def resolve(url: str) -> str | None:
        if url not in cache:
            try:
                final = safe_fetch.resolve_redirects(url, resolver=resolver, transport=transport)
                cache[url] = final if final != url else None
            except safe_fetch.FetchError:
                cache[url] = None
        return cache[url]

    return resolve


def retry_task(task_id: int) -> str:
    """CLI retry-task（H-08 的 MVP 形态）：
    - 已拿到 provider_task_id（timeout / dead / 部分失败）→ 重新轮询拉取，不重复提交
    - 没拿到（提交失败）→ 回到 pending，沿用原 consumer_task_id 重提
    """
    with system_session() as s, s.begin():
        task = s.get(ProviderTask, task_id, with_for_update=True)
        if task is None:
            raise ValueError(f"任务不存在：{task_id}")
        if task.status in ("completed",):
            return "already_completed"
        if task.provider_task_id:
            task.status, task.timeout_at = "processing", utcnow() + timedelta(minutes=30)
            task.last_polled_at = None
            return "repoll"
        task.status, task.retry_count = "pending", 0
        return "resubmit"
