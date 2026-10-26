"""系统管理的其余部分（仅 owner）：数据源与能力矩阵、单价表、口径变更登记（H-11、H-12）、
字典维护（H-19）、「监测成本 / 服务费」占比（C-08）、大模型路由与用量。

所有改配置的操作都写审计日志（《管理端功能设计》§7.9：单价表、告警阈值、字典都算系统配置）。
"""

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.timeutil import biz_date, month_start, utcnow
from app.db.models import (
    DailyCostSummary,
    LlmCallLog,
    LlmRouteConfig,
    PlatformDict,
    PriceTable,
    PromptTemplate,
    ProviderSubtask,
    ProviderTask,
    Workspace,
)
from app.db.session import system_session
from app.providers import get_provider
from app.services import audit, settings_store
from app.services.audit import Actor
from app.services.cost import DEFAULT_PRICES
from app.services.monitoring.judgments import FILLABLE

MODES = ("search", "reasoning_search")
DICT_REGIONS = "dict_regions"  # {"items": [{"code": "...", "name": "..."}]}
DICT_INDUSTRIES = "dict_industries"  # {"items": ["..."]}
THIN_MARGIN = Decimal("0.5")  # 成本超过服务费一半：利润偏薄，标黄
FIELD_LABELS = {
    "answer_text": "回答原文", "reasoning_text": "推理过程", "search_keywords": "检索词",
    "recommended_questions": "推荐追问", "mention_position": "提及位置", "mention_context": "提及语境",
    "sentiment": "情感", "category_ranking": "品类排名", "references": "信源（搜到 / 引用）",
    "brand_rankings": "全部品牌排名", "keyword_evals": "正负面关键词", "videos": "视频来源",
    "screenshot_url": "截图", "share_url": "分享链接", "cost": "单条费用",
}  # fmt: skip


# ---- 数据源与能力矩阵（H-11） ------------------------------------------------------------


@dataclass
class PlatformHealth:
    platform_code: str
    completed: int
    failed: int
    pending: int


@dataclass
class ProviderInfo:
    name: str
    version: str | None
    fields: list[tuple[str, str, bool, bool]]  # (字段, 中文名, 是否提供, 缺失时是否由本地模型补算)
    flags: dict[str, bool]
    qps: float
    health: list[PlatformHealth]
    submission_paused: dict[str, Any] | None
    balance: dict[str, Any] | None


def provider_info(days: int = 7) -> ProviderInfo:
    provider = get_provider()
    caps = provider.capabilities()
    since = biz_date() - timedelta(days=days - 1)
    with system_session() as s:
        rows = s.execute(
            select(ProviderSubtask.platform_code, ProviderSubtask.status, func.count())
            .join(ProviderTask, ProviderTask.id == ProviderSubtask.provider_task_id)
            .where(ProviderTask.provider == provider.name, ProviderTask.run_date >= since)
            .group_by(ProviderSubtask.platform_code, ProviderSubtask.status)
        ).all()
    by_platform: dict[str, PlatformHealth] = {}
    for code, status, n in rows:
        h = by_platform.setdefault(code, PlatformHealth(code, 0, 0, 0))
        if status == "completed":
            h.completed += n
        elif status == "failed":
            h.failed += n
        else:
            h.pending += n
    fields = [(f, FIELD_LABELS[f], f in caps.answer_fields, f in FILLABLE and f not in caps.answer_fields)
              for f in FIELD_LABELS]  # fmt: skip
    return ProviderInfo(
        name=provider.name, version=getattr(provider, "version", None), fields=fields,
        flags={"lookup_by_consumer_task_id": caps.lookup_by_consumer_task_id, "callback": caps.callback,
               "balance": caps.balance, "reconciliation": caps.reconciliation},
        qps=get_settings().provider_qps, health=sorted(by_platform.values(), key=lambda h: h.platform_code),
        submission_paused=settings_store.get(settings_store.SUBMISSION_PAUSED),
        balance=settings_store.get(settings_store.PROVIDER_BALANCE),
    )  # fmt: skip


# ---- 单价表 -----------------------------------------------------------------------------


@dataclass
class PriceRow:
    platform_code: str
    mode: str
    unit_price: Decimal
    is_default: bool  # 没实测过、也没手工填：成本预估用的是默认单价
    measured_at: Any
    sample_count: int | None
    note: str | None


def price_table() -> list[PriceRow]:
    provider = get_provider().name
    with system_session() as s:
        platforms = list(s.scalars(select(PlatformDict.code).order_by(PlatformDict.sort_order, PlatformDict.code)))
        priced = s.scalars(select(PriceTable).where(PriceTable.provider == provider))
        rows = {(r.platform_code, r.mode): r for r in priced}
    out = []
    for code in platforms:
        for mode in MODES:
            r = rows.get((code, mode))
            if r is None:
                out.append(PriceRow(code, mode, DEFAULT_PRICES[mode], True, None, None, None))
            else:
                out.append(PriceRow(code, mode, r.unit_price, False, r.measured_at, r.sample_count, r.note))
    return out


def update_prices(items: list[dict[str, Any]], actor: Actor) -> list[PriceRow]:
    """手工修正单价（例如供应商通知调价）。实测的结果走 measure-price，会覆盖这里填的值。"""
    provider = get_provider().name
    with system_session() as s, s.begin():
        known = set(s.scalars(select(PlatformDict.code)))
        before = {(r.platform_code, r.mode): str(r.unit_price)
                  for r in s.scalars(select(PriceTable).where(PriceTable.provider == provider))}  # fmt: skip
        for item in items:
            if item["platform_code"] not in known:
                raise Unprocessable(f"未知平台：{item['platform_code']}")
            values = dict(provider=provider, platform_code=item["platform_code"], mode=item["mode"],
                          unit_price=item["unit_price"], note=item.get("note"), updated_at=utcnow())  # fmt: skip
            s.execute(
                insert(PriceTable).values(**values)
                .on_conflict_do_update(index_elements=["provider", "platform_code", "mode"], set_=values)
            )  # fmt: skip
    changed = [
        {"platform": i["platform_code"], "mode": i["mode"], "before": before.get((i["platform_code"], i["mode"])),
         "after": str(i["unit_price"])}
        for i in items
    ]  # fmt: skip
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="price_table", detail={"manual": changed})
    return price_table()


# ---- 口径变更登记（D-07、H-12） -------------------------------------------------------------


def metric_breaks() -> list[dict[str, Any]]:
    items = (settings_store.get(settings_store.METRIC_BREAKS) or {}).get("items", [])
    return sorted(items, key=lambda i: i["date"])


def add_metric_break(day: date, label: str, actor: Actor) -> list[dict[str, Any]]:
    items = metric_breaks()
    if any(i["date"] == str(day) for i in items):
        raise Conflict(f"{day} 已登记过口径变更，先删除再登记")
    items.append({"date": str(day), "label": label.strip(), "created_at": utcnow().isoformat(),
                  "created_by": actor.email})  # fmt: skip
    settings_store.put(settings_store.METRIC_BREAKS, {"items": items}, "口径变更登记：趋势图在这些日期标断层（D-07）")
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="metric_break", object_id=str(day),
                 detail={"label": label})  # fmt: skip
    return metric_breaks()


def remove_metric_break(day: date, actor: Actor) -> None:
    items = metric_breaks()
    left = [i for i in items if i["date"] != str(day)]
    if len(left) == len(items):
        raise NotFound()
    settings_store.put(settings_store.METRIC_BREAKS, {"items": left})
    audit.record(audit.Action.DELETE, actor, object_type="metric_break", object_id=str(day))


# ---- 字典（H-19） ---------------------------------------------------------------------------


def platforms() -> list[PlatformDict]:
    with system_session() as s:
        rows = list(s.scalars(select(PlatformDict).order_by(PlatformDict.sort_order, PlatformDict.code)))
        s.expunge_all()
    return rows


def create_platform(values: dict[str, Any], actor: Actor) -> PlatformDict:
    with system_session() as s, s.begin():
        if s.get(PlatformDict, values["code"]) is not None:
            raise Conflict(f"平台代码 {values['code']} 已存在")
        row = PlatformDict(**values)
        s.add(row)
        s.flush()
        s.expunge(row)
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="platform_dict", object_id=values["code"],
                 detail={"created": values})  # fmt: skip
    return row


def update_platform(code: str, changes: dict[str, Any], actor: Actor) -> PlatformDict:
    with system_session() as s, s.begin():
        row = s.get(PlatformDict, code, with_for_update=True)
        if row is None:
            raise NotFound()
        before = {k: getattr(row, k) for k in changes}
        for k, v in changes.items():
            setattr(row, k, v)
        s.flush()
        s.expunge(row)
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="platform_dict", object_id=code,
                 detail={"before": before, "after": changes})  # fmt: skip
    return row


def dict_items(key: str) -> list[Any]:
    return list((settings_store.get(key) or {}).get("items", []))


def put_dict(key: str, items: list[Any], actor: Actor, description: str) -> list[Any]:
    settings_store.put(key, {"items": items}, description)
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="dict", object_id=key, detail={"count": len(items)})
    return items


# ---- 「监测成本 / 服务费」占比（C-08） -------------------------------------------------------------


@dataclass
class CostRow:
    workspace_id: int
    workspace_name: str
    status: str
    geo_calls: int
    geo_cost: Decimal
    llm_calls: int
    llm_cost: Decimal
    service_fee: Decimal | None
    projected: Decimal  # 当月：按已过天数线性外推到月底；往月 = 实际
    verdict: str  # loss（成本 ≥ 服务费）/ thin（≥ 一半）/ ok / no_fee（没填服务费，无法判断）

    @property
    def total(self) -> Decimal:
        return self.geo_cost + self.llm_cost


@dataclass
class CostSummary:
    month: date
    elapsed_days: int
    days_in_month: int
    rows: list[CostRow] = field(default_factory=list)


def cost_summary(month: date | None = None) -> CostSummary:
    today = biz_date()
    start = month_start(month or today)
    days_in_month = calendar.monthrange(start.year, start.month)[1]
    end = start + timedelta(days=days_in_month - 1)
    current = start == month_start(today)
    elapsed = (today - start).days + 1 if current else days_in_month
    with system_session() as s:
        usage: dict[int, dict[str, tuple[int, Decimal]]] = defaultdict(dict)
        for ws_id, source, calls, amount in s.execute(
            select(DailyCostSummary.workspace_id, DailyCostSummary.source, func.sum(DailyCostSummary.call_count),
                   func.sum(DailyCostSummary.total_amount))
            .where(DailyCostSummary.stat_date.between(start, end), DailyCostSummary.workspace_id.is_not(None))
            .group_by(DailyCostSummary.workspace_id, DailyCostSummary.source)
        ):  # fmt: skip
            usage[ws_id][source] = (int(calls or 0), Decimal(amount or 0))
        workspaces = list(s.scalars(select(Workspace).where(Workspace.deleted_at.is_(None)).order_by(Workspace.id)))
    out = CostSummary(start, elapsed, days_in_month)
    for ws in workspaces:
        u = usage.get(ws.id, {})
        if ws.status == "archived" and not u:
            continue
        geo_calls, geo_cost = u.get("geo_api", (0, Decimal(0)))
        llm_calls, llm_cost = u.get("llm", (0, Decimal(0)))
        total = geo_cost + llm_cost
        projected = (total / elapsed * days_in_month).quantize(Decimal("0.0001")) if current and elapsed else total
        fee = ws.service_fee
        if not fee:
            verdict = "no_fee"
        elif projected >= fee:
            verdict = "loss"
        elif projected >= fee * THIN_MARGIN:
            verdict = "thin"
        else:
            verdict = "ok"
        out.rows.append(CostRow(ws.id, ws.name, ws.status, geo_calls, geo_cost, llm_calls, llm_cost, fee, projected,
                                verdict))  # fmt: skip
    order = {"loss": 0, "thin": 1, "no_fee": 2, "ok": 3}
    out.rows.sort(key=lambda r: (order[r.verdict], -r.total))
    return out


# ---- 大模型路由与用量 --------------------------------------------------------------------


@dataclass
class RouteRow:
    route: LlmRouteConfig
    prompt_versions: list[tuple[str, int]]  # 启用中的 (版本, A/B 权重)


def llm_routes() -> list[RouteRow]:
    with system_session() as s:
        routes = list(s.scalars(select(LlmRouteConfig).order_by(LlmRouteConfig.task_type)))
        active: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for task, version, weight in s.execute(
            select(PromptTemplate.task_type, PromptTemplate.version, PromptTemplate.ab_weight)
            .where(PromptTemplate.is_active)
            .order_by(PromptTemplate.task_type, PromptTemplate.version)
        ):
            active[task].append((version, weight))
        s.expunge_all()
    return [RouteRow(r, active.get(r.task_type, [])) for r in routes]


@dataclass
class UsageRow:
    task_type: str
    provider: str | None
    model: str | None
    calls: int
    ok: int
    failed: int  # invalid / refused / error
    input_tokens: int
    output_tokens: int
    cost: Decimal
    avg_latency_ms: int | None


def llm_usage(days: int = 30) -> list[UsageRow]:
    since = biz_date() - timedelta(days=days - 1)
    ok = func.count().filter(LlmCallLog.status == "ok")
    with system_session() as s:
        rows = s.execute(
            select(LlmCallLog.task_type, LlmCallLog.provider, LlmCallLog.model, func.count(), ok,
                   func.coalesce(func.sum(LlmCallLog.input_tokens), 0),
                   func.coalesce(func.sum(LlmCallLog.output_tokens), 0),
                   func.coalesce(func.sum(LlmCallLog.cost), 0), func.avg(LlmCallLog.latency_ms))
            .where(LlmCallLog.run_date >= since)
            .group_by(LlmCallLog.task_type, LlmCallLog.provider, LlmCallLog.model)
            .order_by(case((LlmCallLog.task_type.like("smoke:%"), 1), else_=0), LlmCallLog.task_type, LlmCallLog.model)
        ).all()  # fmt: skip
    return [
        UsageRow(task, provider, model, int(calls), int(n_ok), int(calls) - int(n_ok), int(tin), int(tout),
                 Decimal(cost), None if latency is None else int(latency))
        for task, provider, model, calls, n_ok, tin, tout, cost, latency in rows
    ]  # fmt: skip
