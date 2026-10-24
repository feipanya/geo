"""/api/system 任务与队列（H-07 – H-09）、告警规则与记录（H-10），仅 owner。

重试与手动入队和 CLI 共用同一套服务逻辑，这里只多做一步：把动作交给 Worker。
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, Field

from app.api.deps import ActorDep, OwnerDep
from app.core.errors import NotFound
from app.core.money import to_api_str
from app.core.timeutil import biz_date
from app.services import alert_admin, alerts, audit, corrections, ops, system_admin
from app.tasks import monitor as monitor_tasks

router = APIRouter(prefix="/api/system", tags=["system"])
TaskId = Annotated[int, Path(ge=1)]
RuleId = Annotated[int, Path(ge=1)]


# ---- 任务与队列 -------------------------------------------------------------------------


class TaskRowOut(BaseModel):
    id: int
    workspace_id: int
    workspace_name: str
    brand_id: int
    brand_name: str
    consumer_task_id: str
    run_date: date
    tier: str
    status: str
    subtask_count: int | None
    failed_subtasks: int
    submitted_at: datetime | None
    completed_at: datetime | None
    timeout_at: datetime | None
    last_polled_at: datetime | None
    retry_count: int
    error_code: str | None
    error_message: str | None
    actual_cost: str | None


def _task_out(r: ops.TaskRow) -> TaskRowOut:
    return TaskRowOut(**{**r.__dict__, "actual_cost": None if r.actual_cost is None else to_api_str(r.actual_cost)})


class BreakdownOut(BaseModel):
    workspace_id: int
    workspace_name: str
    platform_code: str
    completed: int
    failed: int
    in_progress: int  # 还没拉到结果的子任务


class DaySummaryOut(BaseModel):
    run_date: date
    tasks: dict[str, int]
    subtasks: dict[str, int]
    breakdown: list[BreakdownOut]


@router.get("/tasks")
def day_summary(_owner: OwnerDep, run_date: date | None = None) -> DaySummaryOut:
    """某天（默认今天）的执行概况：任务与子任务按状态计数，子任务按客户 × 平台拆分。"""
    r = ops.day_summary(run_date or biz_date())
    return DaySummaryOut(
        run_date=r.run_date, tasks=r.tasks, subtasks=r.subtasks,
        breakdown=[
            BreakdownOut(workspace_id=b.workspace_id, workspace_name=b.workspace_name, platform_code=b.platform_code,
                         completed=b.counts.get("completed", 0), failed=b.counts.get("failed", 0),
                         in_progress=sum(n for k, n in b.counts.items() if k not in ("completed", "failed")))
            for b in r.breakdown
        ],
    )  # fmt: skip


@router.get("/tasks/failed")
def failed_tasks(_owner: OwnerDep, days: int = Query(default=7, ge=1, le=60)) -> list[TaskRowOut]:
    """失败、转 dead、部分失败的任务。"""
    return [_task_out(r) for r in ops.failed_tasks(days)]


@router.get("/tasks/pending-timeout")
def pending_timeout(_owner: OwnerDep) -> list[TaskRowOut]:
    """★ 超过 30 分钟仍未完成的任务：跨境回调丢失或供应商处理变慢的直接信号。"""
    return [_task_out(r) for r in ops.pending_timeout()]


class RetryOut(BaseModel):
    task_id: int
    action: Literal["repoll", "resubmit", "already_completed"]
    message: str


RETRY_MESSAGES = {
    "repoll": "已重新轮询拉取（不会重复提交、不会重复扣费）",
    "resubmit": "已沿用原 consumerTaskId 重新提交",
    "already_completed": "任务已完成，无需重试",
}


def _retry(task_id: int, actor) -> RetryOut:
    if not ops.task_exists(task_id):
        raise NotFound(f"任务 {task_id} 不存在")
    action = ops.retry(task_id, actor)
    monitor_tasks.dispatch_retry(task_id, action)
    return RetryOut(task_id=task_id, action=action, message=RETRY_MESSAGES[action])


@router.post("/tasks/{provider_task_id}/retry")
def retry_task(_owner: OwnerDep, actor: ActorDep, provider_task_id: TaskId) -> RetryOut:
    """★ 手动重试：已拿到供应商任务号的重新轮询拉取，没拿到的沿用原 ID 重提（供应商侧幂等）。"""
    return _retry(provider_task_id, actor)


class RetryBatchIn(BaseModel):
    task_ids: list[int] = Field(min_length=1, max_length=100)


@router.post("/tasks/retry-batch")
def retry_batch(body: RetryBatchIn, _owner: OwnerDep, actor: ActorDep) -> list[RetryOut]:
    return [_retry(task_id, actor) for task_id in dict.fromkeys(body.task_ids)]


class EnqueueIn(BaseModel):
    ws_id: int = Field(ge=1)
    brand_id: int | None = Field(default=None, ge=1)
    tier: Literal["core", "important", "longtail", "control"]
    run_date: date | None = None


class EnqueueOut(BaseModel):
    created: int
    skipped_existing: int
    skipped_by_quota: list[str]
    locked_out: bool  # 计划任务正在入队，这次跳过


@router.post("/tasks/enqueue")
def enqueue(body: EnqueueIn, _owner: OwnerDep, actor: ActorDep) -> EnqueueOut:
    """手动触发入队：某客户（某品牌）某层立即跑一次。不看频率是否到期，照样过配额闸，会产生检测费用。"""
    r = ops.enqueue_now(body.ws_id, body.brand_id, body.tier, body.run_date or biz_date(), actor)
    for task_id in r.created_task_ids:
        monitor_tasks.submit_task.delay(task_id)
    return EnqueueOut(created=len(r.created_task_ids), skipped_existing=r.skipped_existing,
                      skipped_by_quota=r.skipped_by_quota, locked_out=r.locked_out)  # fmt: skip


class QueueStatsOut(BaseModel):
    broker_queue: int | None
    in_flight: dict[str, int]
    overdue: int
    last_polled_at: datetime | None
    jobs: dict[str, int]
    submission_paused: dict[str, Any] | None


@router.get("/queue/stats")
def queue_stats(_owner: OwnerDep) -> QueueStatsOut:
    return QueueStatsOut(**ops.queue_stats().__dict__)


# ---- 告警规则与记录（H-10） -------------------------------------------------------------------


class AlertRuleOut(BaseModel):
    id: int
    workspace_id: int | None  # null = 全局规则
    workspace_name: str | None
    rule_type: str
    label: str
    threshold: dict[str, Any]
    channels: list[str]
    recipients: list[str]
    silence_minutes: int
    is_active: bool
    updated_at: datetime


class RuleTypeOut(BaseModel):
    rule_type: str
    label: str
    fields: dict[str, Any]  # 阈值字段的 JSON Schema（前端据此给出可填的项与范围）


class AlertRulesOut(BaseModel):
    rules: list[AlertRuleOut]
    types: list[RuleTypeOut]
    channels: list[str]
    configured: dict[str, bool]  # 服务器 .env 里配了哪些渠道（邮件 = SMTP 与 ALERT_EMAIL_TO 都配了）


def _rule_out(rule, workspace_name: str | None = None) -> AlertRuleOut:
    return AlertRuleOut(
        id=rule.id, workspace_id=rule.workspace_id, workspace_name=workspace_name, rule_type=rule.rule_type,
        label=alert_admin.LABELS.get(rule.rule_type, rule.rule_type), threshold=rule.threshold,
        channels=list(rule.channels), recipients=list(rule.recipients or []), silence_minutes=rule.silence_minutes,
        is_active=rule.is_active, updated_at=rule.updated_at,
    )  # fmt: skip


@router.get("/alert-rules")
def alert_rules(_owner: OwnerDep) -> AlertRulesOut:
    """全局规则 + 按客户覆盖（客户级优先）。停用的规则不再推送（critical 级除外）。"""
    return AlertRulesOut(
        rules=[_rule_out(r.rule, r.workspace_name) for r in alert_admin.list_rules()],
        types=[RuleTypeOut(rule_type=k, label=alert_admin.LABELS[k], fields=m.model_json_schema().get("properties", {}))
               for k, m in alert_admin.THRESHOLDS.items()],
        channels=list(alert_admin.CHANNELS), configured=alerts.configured_channels(),
    )  # fmt: skip


class AlertTestIn(BaseModel):
    channel: Literal["wecom", "feishu", "email"] | None = None  # 不传 = 全部已配置的渠道


class ChannelResultOut(BaseModel):
    ok: bool | None = None
    status: int | None = None  # HTTP 状态码
    errcode: int | str | None = None  # 企业微信 errcode / 飞书 code：HTTP 200 也可能是失败
    errmsg: str | None = None
    error: str | None = None
    note: str | None = None


@router.post("/alert-rules/test")
def test_alert(body: AlertTestIn, _owner: OwnerDep, actor: ActorDep) -> dict[str, ChannelResultOut]:
    """按真实推送链路发一条测试消息（M5 告警链路实测）；不写告警记录，写审计日志。"""
    results = alerts.send_test(body.channel)
    audit.record(audit.Action.ALERT_TEST, actor, object_type="alert_channel", object_id=body.channel or "all",
                 detail={"results": {k: bool(v.get("ok")) for k, v in results.items()}})  # fmt: skip
    return {k: ChannelResultOut(**v) for k, v in results.items()}


RuleType = Literal[
    "balance_low", "quota_reached", "mention_drop", "competitor_overtake", "negative_spike", "task_failure",
    "pending_timeout", "disk", "backup_failed", "service_expiring", "data_retention",
]  # fmt: skip


class AlertRuleIn(BaseModel):
    rule_type: RuleType
    workspace_id: int | None = Field(default=None, ge=1)
    threshold: dict[str, Any] = Field(default_factory=dict)
    channels: list[str] = Field(default_factory=lambda: ["wecom"], max_length=3)
    recipients: list[str] = Field(default_factory=list, max_length=20)
    silence_minutes: int = Field(default=60, ge=0, le=10080)
    is_active: bool = True


class AlertRulePatch(BaseModel):
    threshold: dict[str, Any] | None = None
    channels: list[str] | None = Field(default=None, max_length=3)
    recipients: list[str] | None = Field(default=None, max_length=20)
    silence_minutes: int | None = Field(default=None, ge=0, le=10080)
    is_active: bool | None = None


@router.post("/alert-rules", status_code=201)
def create_alert_rule(body: AlertRuleIn, _owner: OwnerDep, actor: ActorDep) -> AlertRuleOut:
    """按客户覆盖全局阈值；同一客户同一类型只能有一条。"""
    return _rule_out(alert_admin.create_rule(body.model_dump(), actor))


@router.patch("/alert-rules/{rule_id}")
def update_alert_rule(body: AlertRulePatch, _owner: OwnerDep, actor: ActorDep, rule_id: RuleId) -> AlertRuleOut:
    return _rule_out(alert_admin.update_rule(rule_id, body.model_dump(exclude_unset=True), actor))


@router.delete("/alert-rules/{rule_id}", status_code=204)
def delete_alert_rule(_owner: OwnerDep, actor: ActorDep, rule_id: RuleId) -> None:
    """只能删客户级覆盖；全局规则只能停用。"""
    alert_admin.delete_rule(rule_id, actor)


class AlertLogOut(BaseModel):
    id: int
    level: str
    title: str
    message: str | None
    workspace_id: int | None
    workspace_name: str | None
    rule_type: str | None
    triggered_at: datetime
    notified: bool  # 至少一个渠道推送成功
    channel_result: dict[str, Any] | None


@router.get("/alert-logs")
def alert_logs(
    _owner: OwnerDep,
    days: int = Query(default=7, ge=1, le=90),
    level: Literal["low", "medium", "high", "critical"] | None = None,
    workspace_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=200, ge=1, le=1000),
) -> list[AlertLogOut]:
    rows = alert_admin.list_logs(days=days, level=level, workspace_id=workspace_id, limit=limit)
    return [AlertLogOut(**r.__dict__) for r in rows]


# ---- 跨客户人工校正队列（E-14） -------------------------------------------------------------


class CrossQueueItem(BaseModel):
    id: int
    run_date: date
    workspace_id: int
    workspace_name: str
    brand_id: int
    brand_name: str
    question: str
    platform_code: str
    platform_name: str
    answer_text: str | None
    mention_context: str | None
    mention_position: int | None
    sentiment: str | None
    llm_filled: list[str] | None
    highlight_own: list[str]
    highlight_competitors: list[str]


class CrossQueueOut(BaseModel):
    items: list[CrossQueueItem]
    unreviewed_total: int


@router.get("/corrections/queue")
def cross_client_queue(
    _owner: OwnerDep,
    days: int = Query(default=7, ge=1, le=90),
    size: int = Query(default=20, ge=1, le=100),
    platforms: str | None = Query(default=None, description="逗号分隔的平台代码"),
) -> CrossQueueOut:
    """跨客户随机抽检：每周质量抽检 SOP 一次抽全部在服客户。校正仍提交到各品牌下的校正端点。"""
    wanted = [p.strip() for p in platforms.split(",") if p.strip()] if platforms else None
    total, items = corrections.cross_client(biz_date(), days, size, wanted)
    names = {p.code: p.name for p in system_admin.platforms()}  # 含已停用的平台：历史回答照样要显示名字
    return CrossQueueOut(
        unreviewed_total=total,
        items=[
            CrossQueueItem(
                id=it.answer.id, run_date=it.answer.run_date, workspace_id=it.answer.workspace_id,
                workspace_name=it.workspace_name, brand_id=it.answer.brand_id, brand_name=it.brand_name,
                question=it.question, platform_code=it.answer.platform_code,
                platform_name=names.get(it.answer.platform_code, it.answer.platform_code),
                answer_text=it.answer.answer_text, mention_context=it.answer.mention_context,
                mention_position=it.answer.mention_position, sentiment=it.answer.sentiment,
                llm_filled=it.answer.llm_filled, highlight_own=it.own_terms, highlight_competitors=it.competitor_terms,
            )
            for it in items
        ],
    )  # fmt: skip
