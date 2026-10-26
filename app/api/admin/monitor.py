"""监测配置与成本预估（B-05、C-03，《API 接口规范》§5）。

- 每个 tier 一份配置：平台组合、模式、截图、双端对比、频率
- estimate-cost 可传入未保存的配置，改一个参数就重算一次（"本配置预计 ¥589/月"）
- operator 能改配置但看不到钱（《管理端功能设计》§7.2）：没有 VIEW_COST 的用户只拿到次数与配额影响
"""

from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.admin.common import brand_or_404
from app.api.deps import WorkspaceAccess, client_meta, require
from app.core.errors import Unprocessable
from app.core.timeutil import biz_date, utcnow
from app.db.models import MonitorConfig, PlatformDict
from app.providers import get_provider
from app.services import audit, cost
from app.services.monitoring import rules
from app.services.permissions import Perm, allowed

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor-configs", tags=["monitor"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
CanEdit = Annotated[WorkspaceAccess, Depends(require(Perm.EDIT_MONITOR_CONFIG))]
BrandId = Annotated[int, Path(ge=1)]


class MonitorConfigIn(BaseModel):
    tier: Literal["core", "important", "longtail", "control"]
    platform_codes: list[str] = Field(min_length=1, max_length=50)
    mode: Literal["search", "reasoning_search"] = "search"
    screenshot: Literal[0, 1, 2] = 1
    dual_device: bool = False
    frequency_type: Literal["daily", "weekly", "monthly"]
    frequency_detail: dict[str, Any] | None = None
    is_active: bool = True


class MonitorConfigOut(MonitorConfigIn):
    id: int


def _validated(access: WorkspaceAccess, body: MonitorConfigIn) -> MonitorConfigIn:
    enabled = set(access.session.scalars(select(PlatformDict.code).where(PlatformDict.is_enabled)))
    unknown = sorted(set(body.platform_codes) - enabled)
    if unknown:
        raise Unprocessable(f"未知或未启用的平台：{', '.join(unknown)}", code="UNKNOWN_PLATFORM")
    try:
        detail = rules.validate_frequency(body.frequency_type, body.frequency_detail)
    except ValueError as exc:
        raise Unprocessable(str(exc), code="INVALID_FREQUENCY") from exc
    return body.model_copy(
        update={"frequency_detail": detail, "platform_codes": list(dict.fromkeys(body.platform_codes))}
    )


def _out(c: MonitorConfig) -> MonitorConfigOut:
    return MonitorConfigOut(
        id=c.id, tier=c.tier, platform_codes=c.platform_codes, mode=c.mode, screenshot=c.screenshot,
        dual_device=c.dual_device, frequency_type=c.frequency_type, frequency_detail=c.frequency_detail,
        is_active=c.is_active,
    )  # fmt: skip


@router.get("")
def list_configs(access: CanView, brand_id: BrandId) -> list[MonitorConfigOut]:
    brand_or_404(access, brand_id)
    rows = access.session.scalars(select(MonitorConfig).where(MonitorConfig.brand_id == brand_id))
    return sorted((_out(c) for c in rows), key=lambda c: rules.TIERS.index(c.tier))


@router.put("")
def upsert_configs(
    body: list[MonitorConfigIn], request: Request, access: CanEdit, brand_id: BrandId
) -> list[MonitorConfigOut]:
    """按 tier 覆盖传入的配置；没传的 tier 保持不变。配置变更影响成本，写审计日志。"""
    brand_or_404(access, brand_id)
    if len({c.tier for c in body}) != len(body):
        raise Unprocessable("同一 tier 只能有一份配置", code="DUPLICATE_TIER")
    existing = {
        c.tier: c for c in access.session.scalars(select(MonitorConfig).where(MonitorConfig.brand_id == brand_id))
    }
    changes = []
    for item in (_validated(access, c) for c in body):
        row = existing.get(item.tier) or MonitorConfig(
            workspace_id=access.workspace_id, brand_id=brand_id, tier=item.tier
        )
        before = _out(row).model_dump() if row.id else None
        for key, value in item.model_dump().items():
            setattr(row, key, value)
        row.updated_at = utcnow()
        access.session.add(row)
        changes.append({"tier": item.tier, "before": before, "after": item.model_dump()})
    access.session.flush()
    ip, ua = client_meta(request)
    audit.record(
        audit.Action.CONFIG_CHANGE, access.user.actor(ip, ua), workspace_id=access.workspace_id,
        object_type="monitor_config", object_id=brand_id, detail={"changes": changes},
    )  # fmt: skip
    return list_configs(access, brand_id)


class EstimateIn(BaseModel):
    configs: list[MonitorConfigIn] | None = Field(default=None, description="未保存的配置；不传则用已保存的")


class TierBreakdown(BaseModel):
    tier: str
    calls: int
    reasoning_calls: int
    question_count: int
    platform_count: int
    runs_per_month: int
    cost: Decimal | None


class QuotaOut(BaseModel):
    limit: int | None
    used: int
    will_exceed: bool


class EstimateOut(BaseModel):
    monthly_calls: int
    monthly_cost: Decimal | None
    breakdown: list[TierBreakdown]
    quota: QuotaOut
    default_price_used: list[str] = Field(description="这些 平台/模式 还没有实测单价，按基础价估算")


@router.post("/estimate-cost")
def estimate_cost(body: EstimateIn, access: CanEdit, brand_id: BrandId) -> EstimateOut:
    brand_or_404(access, brand_id)
    configs = None
    if body.configs is not None:
        configs = [
            MonitorConfig(brand_id=brand_id, **_validated(access, c).model_dump()) for c in body.configs if c.is_active
        ]
    tiers, book = cost.estimate_monthly(access.session, brand_id, get_provider().name, configs)
    can_see_cost = allowed(set(access.roles), Perm.VIEW_COST)
    monthly_calls = sum(t.calls for t in tiers)
    limit, _ = cost.workspace_quota(access.session, access.workspace_id)
    return EstimateOut(
        monthly_calls=monthly_calls,
        monthly_cost=sum((t.cost for t in tiers), Decimal("0.0000")) if can_see_cost else None,
        breakdown=[
            TierBreakdown(
                tier=t.tier,
                calls=t.calls,
                reasoning_calls=t.reasoning_calls,
                question_count=t.question_count,
                platform_count=t.platform_count,
                runs_per_month=t.runs_per_month,
                cost=t.cost if can_see_cost else None,
            )
            for t in tiers
        ],  # fmt: skip
        quota=QuotaOut(
            limit=limit,
            used=cost.month_calls_used(access.session, access.workspace_id),
            will_exceed=limit is not None and monthly_calls > limit,
        ),
        default_price_used=sorted(f"{p}/{m}" for p, m in book.used_default) if can_see_cost else [],
    )


# ---- 手动补跑（H-08）：不看频率是否到期，consumer_task_id 追加 -m{n} -------------------

run_router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}/monitor", tags=["monitor"])


class RunNowIn(BaseModel):
    tier: Literal["core", "important", "longtail", "control"]


class RunNowOut(BaseModel):
    created_tasks: int
    skipped_by_quota: bool


@run_router.post("/run-now", status_code=202)
def run_now(body: RunNowIn, request: Request, access: CanEdit, brand_id: BrandId) -> RunNowOut:
    """会产生费用：要求修改监测配置的权限，并写审计日志。"""
    from app.services.monitoring import scheduling
    from app.tasks import monitor as monitor_tasks

    brand_or_404(access, brand_id)
    result = scheduling.enqueue(body.tier, biz_date(), manual=True, workspace_id=access.workspace_id, brand_id=brand_id)
    ip, ua = client_meta(request)
    audit.record(
        audit.Action.MONITOR_RUN_NOW, access.user.actor(ip, ua), workspace_id=access.workspace_id,
        object_type="brand", object_id=brand_id,
        detail={"tier": body.tier, "tasks": result.created_task_ids, "skipped_by_quota": result.skipped_by_quota},
    )  # fmt: skip
    for task_id in result.created_task_ids:
        monitor_tasks.submit_task.delay(task_id)
    return RunNowOut(created_tasks=len(result.created_task_ids), skipped_by_quota=bool(result.skipped_by_quota))
