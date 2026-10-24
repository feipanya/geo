"""告警规则与记录（H-10，《管理端功能设计》§7.6）+ 指标类告警的每日评估。

- 规则 = 全局一条 + 按客户覆盖（每个客户每种类型最多一条）；阈值按规则类型校验，写错的阈值不让存
- 全局规则只能停用不能删除：删了以后代码里的阈值退回默认值，没人知道
- 指标类告警（提及率骤降、负面新增、竞品反超、服务期到期、数据保留期到期）由 `evaluate-alerts` 每天跑一次；
  提及率骤降按 7 日滚动 + 显著性判定，不按固定百分比（《技术方案》§9.3）
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.timeutil import biz_date, utcnow
from app.db.models import AlertLog, AlertRule, Brand, Workspace
from app.db.session import system_session, workspace_session
from app.services import alerts, audit, competition, metrics, overview, workspaces
from app.services.audit import Actor
from app.services.metrics import Filters

CHANNELS = alerts.CHANNELS


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BalanceLow(_Strict):
    runway_days: int = Field(ge=1, le=90)


class QuotaReached(_Strict):
    percents: list[int] = Field(min_length=1, max_length=5)


class MentionDrop(_Strict):
    window_days: int = Field(default=7, ge=7, le=30)
    min_samples: int = Field(default=30, ge=10, le=1000)
    min_z: float = Field(default=2, ge=1, le=5)
    min_change_pp: float = Field(default=5, ge=1, le=50)


class CompetitorOvertake(_Strict):
    min_samples: int = Field(default=30, ge=10, le=1000)  # 两个窗口的回答数都够才比


class NegativeSpike(_Strict):
    min_new: int = Field(default=3, ge=1, le=1000)  # 最近一天新增负面回答数
    max_rate: float | None = Field(default=None, gt=0, lt=1)  # 近 7 日负面率超过它标红并告警


class TaskFailure(_Strict):
    rate: float = Field(gt=0, lt=1)


class PendingTimeout(_Strict):
    count: int = Field(ge=1, le=10000)


class Disk(_Strict):
    percent: int = Field(ge=50, le=99)


class Empty(_Strict):
    pass


class ServiceExpiring(_Strict):
    days: list[int] = Field(min_length=1, max_length=5)


class DataRetention(_Strict):
    days: list[int] = Field(min_length=1, max_length=5)  # 保留期截止前几天提醒；截止当天起每天提醒（M6）


THRESHOLDS: dict[str, type[BaseModel]] = {
    "balance_low": BalanceLow, "quota_reached": QuotaReached, "mention_drop": MentionDrop,
    "competitor_overtake": CompetitorOvertake, "negative_spike": NegativeSpike, "task_failure": TaskFailure,
    "pending_timeout": PendingTimeout, "disk": Disk, "backup_failed": Empty, "service_expiring": ServiceExpiring,
    "data_retention": DataRetention,
}  # fmt: skip
LABELS = {
    "balance_low": "API 余额不足", "quota_reached": "客户配额触顶", "mention_drop": "提及率骤降",
    "competitor_overtake": "竞品反超", "negative_spike": "负面提及新增", "task_failure": "任务失败",
    "pending_timeout": "pending 任务超时", "disk": "磁盘水位", "backup_failed": "备份失败",
    "service_expiring": "服务期即将到期", "data_retention": "数据保留期到期",
}  # fmt: skip


def validate_threshold(rule_type: str, threshold: dict[str, Any]) -> dict[str, Any]:
    model = THRESHOLDS.get(rule_type)
    if model is None:
        raise Unprocessable(f"未知的规则类型：{rule_type}")
    try:
        parsed = model.model_validate(threshold)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(x) for x in first["loc"]) or "threshold"
        raise Unprocessable(f"阈值不合法（{where}）：{first['msg']}") from exc
    values = parsed.model_dump(exclude_none=True)
    for key in ("percents", "days"):
        if key in values:
            if any(v < 1 or v > (100 if key == "percents" else 365) for v in values[key]):
                raise Unprocessable(f"阈值不合法（{key}）：超出范围")
            values[key] = sorted(set(values[key]), reverse=key == "days")
    return values


# ---- 规则 CRUD ----------------------------------------------------------------------


@dataclass
class RuleRow:
    rule: AlertRule
    workspace_name: str | None


def list_rules() -> list[RuleRow]:
    with system_session() as s:
        rows = s.execute(
            select(AlertRule, Workspace.name)
            .outerjoin(Workspace, Workspace.id == AlertRule.workspace_id)
            .order_by(AlertRule.rule_type, AlertRule.workspace_id.nulls_first(), AlertRule.id)
        ).all()
        s.expunge_all()
    return [RuleRow(r, name) for r, name in rows]


def _check_channels(channels: list[str]) -> list[str]:
    if bad := sorted(set(channels) - set(CHANNELS)):
        raise Unprocessable(f"不支持的渠道：{'、'.join(bad)}")
    return sorted(set(channels))


def create_rule(values: dict[str, Any], actor: Actor) -> AlertRule:
    rule_type, workspace_id = values["rule_type"], values.get("workspace_id")
    threshold = validate_threshold(rule_type, values.get("threshold") or {})
    with system_session() as s, s.begin():
        if workspace_id is not None and s.get(Workspace, workspace_id) is None:
            raise NotFound("客户不存在")
        scope = AlertRule.workspace_id
        same_scope = scope.is_(None) if workspace_id is None else scope == workspace_id
        q = select(AlertRule.id).where(AlertRule.rule_type == rule_type, same_scope)
        if s.scalar(q):
            raise Conflict("这个客户（或全局）已有同类型规则，直接修改那一条")
        rule = AlertRule(
            workspace_id=workspace_id, rule_type=rule_type, threshold=threshold,
            channels=_check_channels(values.get("channels") or ["wecom"]), recipients=values.get("recipients") or None,
            silence_minutes=values.get("silence_minutes", 60), is_active=values.get("is_active", True),
            updated_at=utcnow(),
        )  # fmt: skip
        s.add(rule)
        s.flush()
        s.refresh(rule)
        s.expunge(rule)
    audit.record(audit.Action.CONFIG_CHANGE, actor, workspace_id=workspace_id, object_type="alert_rule",
                 object_id=rule.id, detail={"created": {"rule_type": rule_type, "threshold": threshold}})  # fmt: skip
    return rule


def update_rule(rule_id: int, changes: dict[str, Any], actor: Actor) -> AlertRule:
    with system_session() as s, s.begin():
        rule = s.get(AlertRule, rule_id, with_for_update=True)
        if rule is None:
            raise NotFound()
        before = {"threshold": rule.threshold, "channels": rule.channels, "recipients": rule.recipients,
                  "silence_minutes": rule.silence_minutes, "is_active": rule.is_active}  # fmt: skip
        if "threshold" in changes:
            rule.threshold = validate_threshold(rule.rule_type, changes["threshold"] or {})
        if "channels" in changes:
            rule.channels = _check_channels(changes["channels"] or [])
        if "recipients" in changes:
            rule.recipients = changes["recipients"] or None
        for key in ("silence_minutes", "is_active"):
            if changes.get(key) is not None:
                setattr(rule, key, changes[key])
        rule.updated_at = utcnow()
        s.flush()
        s.refresh(rule)
        s.expunge(rule)
    after = {k: getattr(rule, k) for k in before}
    audit.record(audit.Action.CONFIG_CHANGE, actor, workspace_id=rule.workspace_id, object_type="alert_rule",
                 object_id=rule_id, detail={"before": before, "after": after})  # fmt: skip
    return rule


def delete_rule(rule_id: int, actor: Actor) -> None:
    with system_session() as s, s.begin():
        rule = s.get(AlertRule, rule_id)
        if rule is None:
            raise NotFound()
        if rule.workspace_id is None:
            raise Conflict("全局规则只能停用，不能删除（删了阈值会退回代码默认值）")
        detail = {"rule_type": rule.rule_type, "threshold": rule.threshold}
        workspace_id = rule.workspace_id
        s.delete(rule)
    audit.record(audit.Action.DELETE, actor, workspace_id=workspace_id, object_type="alert_rule", object_id=rule_id,
                 detail=detail)  # fmt: skip


@dataclass
class LogRow:
    id: int
    level: str
    title: str
    message: str | None
    workspace_id: int | None
    workspace_name: str | None
    rule_type: str | None
    triggered_at: datetime
    notified: bool
    channel_result: dict[str, Any] | None


def list_logs(*, days: int = 7, level: str | None = None, workspace_id: int | None = None,
              limit: int = 200) -> list[LogRow]:  # fmt: skip
    since = utcnow() - timedelta(days=days)
    q = (
        select(AlertLog, Workspace.name, AlertRule.rule_type)
        .outerjoin(Workspace, Workspace.id == AlertLog.workspace_id)
        .outerjoin(AlertRule, AlertRule.id == AlertLog.rule_id)
        .where(AlertLog.triggered_at >= since)
    )
    if level:
        q = q.where(AlertLog.level == level)
    if workspace_id is not None:
        q = q.where(AlertLog.workspace_id == workspace_id)
    with system_session() as s:
        rows = s.execute(q.order_by(AlertLog.triggered_at.desc(), AlertLog.id.desc()).limit(limit)).all()
    return [
        LogRow(a.id, a.level, a.title, a.message, a.workspace_id, name, rule_type, a.triggered_at,
               a.notified_at is not None, a.channel_result)
        for a, name, rule_type in rows
    ]  # fmt: skip


# ---- 指标类告警的每日评估 ---------------------------------------------------------------


@dataclass
class EvalReport:
    checked_brands: int = 0
    raised: int = 0


def _raise(report: EvalReport, *args, **kwargs) -> None:
    if alerts.raise_alert(*args, **kwargs) is not None:
        report.raised += 1


def evaluate(today: date | None = None) -> EvalReport:
    """每天一次（`python -m app.cli evaluate-alerts`）。同一标题在静默期内只推一次。"""
    today = today or biz_date()
    report = EvalReport()
    with system_session() as s:
        running = list(
            s.scalars(select(Workspace).where(Workspace.status.in_(overview.OVERVIEW_STATUSES),
                                              Workspace.deleted_at.is_(None)).order_by(Workspace.id))
        )  # fmt: skip
        s.expunge_all()
    for r in workspaces.retention(today):
        _data_retention(report, r.ws, r.days_left, r.retain_until)
    for ws in running:
        _service_expiring(report, ws, today)
        with workspace_session(ws.id) as s, s.begin():
            brands = s.execute(
                select(Brand.id, Brand.name).where(Brand.deleted_at.is_(None), Brand.is_active).order_by(Brand.id)
            ).all()
            for brand_id, brand_name in brands:
                latest = metrics.latest_run_date(s, brand_id)
                if latest is None:
                    continue
                report.checked_brands += 1
                _brand_checks(report, s, ws, brand_id, brand_name, latest)
    return report


EXPIRING_STATUSES = ("trial", "active")  # 暂停、终止、归档的客户不再提醒（H-03）


def _service_expiring(report: EvalReport, ws: Workspace, today: date) -> None:
    """30 / 15 / 7 天与到期当天各一次；过期后每天一次，直到改状态——不自动暂停（《开发执行方案》§6 M5 口径 5）。"""
    if ws.service_end is None or ws.status not in EXPIRING_STATUSES:
        return
    left = (ws.service_end - today).days
    days = alerts.threshold("service_expiring", ws.id).get("days", [30, 15, 7])
    if left < 0:
        _raise(report, "service_expiring", alerts.Level.HIGH, f"{ws.name} 服务期已过 {-left} 天，仍在监测",
               f"服务期至 {ws.service_end}，检测照常进行、照常花钱。续约就改服务期，不续就改为暂停或终止",
               workspace_id=ws.id)  # fmt: skip
    elif left in days or left == 0:
        title = f"{ws.name} 服务期还剩 {left} 天" if left else f"{ws.name} 服务期今天到期"
        _raise(report, "service_expiring", alerts.Level.MEDIUM, title,
               f"服务期至 {ws.service_end}。续约或调整状态见「客户与套餐」", workspace_id=ws.id)  # fmt: skip


def _data_retention(report: EvalReport, ws: Workspace, left: int, until: date) -> None:
    """数据保留期（H-04，《开发执行方案》§6 M6 口径 4）：截止前 14 / 7 / 1 天各一次（low）；截止当天起每天一次
    （medium，标题按天变，静默期挡不住下一天），直到删除。不自动删除——删除不可逆，由 owner 手动做。"""
    how = (f"保留期至 {until}。到「客户与套餐」→ 该客户「数据导出」先导出交给客户，再删除客户数据。"
           "系统不会自动删除")  # fmt: skip
    if left < 0:
        _raise(report, "data_retention", alerts.Level.MEDIUM, f"{ws.name} 数据保留期已过 {-left} 天", how,
               workspace_id=ws.id)  # fmt: skip
    elif left == 0:
        _raise(report, "data_retention", alerts.Level.MEDIUM, f"{ws.name} 数据保留期今天到期", how, workspace_id=ws.id)
    elif left in alerts.threshold("data_retention", ws.id).get("days", [14, 7, 1]):
        _raise(report, "data_retention", alerts.Level.LOW, f"{ws.name} 数据保留期还剩 {left} 天", how,
               workspace_id=ws.id)  # fmt: skip


def _brand_checks(report: EvalReport, s, ws: Workspace, brand_id: int, brand_name: str, latest: date) -> None:
    who = f"{ws.name} / {brand_name}"
    th = metrics.thresholds(ws.id)
    days = int(th.get("window_days", 7))
    f = Filters(brand_id, latest - timedelta(days=days - 1), latest)
    cur, prev = metrics.total(s, f), metrics.total(s, f.shifted(days))
    x1, n1 = cur.rate("mention_rate")
    x2, n2 = prev.rate("mention_rate")
    change = metrics.compare(x1, n1, x2, n2, th)
    if change.direction == "down":
        _raise(report, "mention_drop", alerts.Level.HIGH, f"{who} 提及率显著下滑",
               f"近 {days} 日提及 {x1}/{n1}，前 {days} 日 {x2}/{n2}（{change.change_pp:+.1f} 个百分点，"
               f"已过显著性判定）。到运营中心看是哪些问题掉了", workspace_id=ws.id)  # fmt: skip

    neg_th = alerts.threshold("negative_spike", ws.id)
    day = metrics.total(s, Filters(brand_id, latest, latest))
    new_negative = day.sentiment["negative"]
    if new_negative >= int(neg_th.get("min_new", 3)):
        _raise(report, "negative_spike", alerts.Level.MEDIUM, f"{who} {latest} 新增 {new_negative} 条负面回答",
               "到「竞品与口碑」看负面关键词，可一键转成应对内容任务", workspace_id=ws.id)  # fmt: skip
    neg_x, neg_n = cur.rate("negative_rate")
    limit = overview.negative_rate_limit(ws.id)
    if neg_n and neg_x / neg_n > limit:
        _raise(report, "negative_spike", alerts.Level.MEDIUM, f"{who} 负面率超过 {limit:.0%}",
               f"近 {days} 日负面 {neg_x}/{neg_n}（分母是提及本品的回答）", workspace_id=ws.id)  # fmt: skip

    min_samples = int(alerts.threshold("competitor_overtake", ws.id).get("min_samples", 30))
    if n1 < min_samples or n2 < min_samples:
        return
    board, _ = competition.ranking_board(s, f)
    prev_board, _ = competition.ranking_board(s, f.shifted(days))
    before = {b.key: b.answers for b in prev_board if b.kind == "competitor"}
    for b in board:
        if b.kind != "competitor":
            continue
        # 出现率反超：本窗口竞品出现在更多回答里，上一窗口还没有
        if b.answers > x1 and before.get(b.key, 0) <= x2:
            _raise(report, "competitor_overtake", alerts.Level.MEDIUM, f"{who} 被「{b.name}」反超",
                   f"近 {days} 日「{b.name}」出现在 {b.answers}/{n1} 条回答里，本品 {x1}/{n1}；"
                   f"前 {days} 日分别是 {before.get(b.key, 0)}/{n2} 与 {x2}/{n2}", workspace_id=ws.id)  # fmt: skip
