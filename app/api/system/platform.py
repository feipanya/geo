"""/api/system 数据源与单价（H-11）、口径变更登记（H-12）、系统健康（H-18）、字典（H-19）、
成本 / 服务费占比（C-08）、大模型路由与用量，仅 owner。金额一律字符串（《API 接口规范》§1.6）。
"""

import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, Field, field_validator

from app.api.deps import ActorDep, OwnerDep
from app.core.errors import Unprocessable
from app.core.money import to_api_str
from app.core.timeutil import utcnow
from app.services import health, jobs, system_admin
from app.tasks.jobs import measure_price

router = APIRouter(prefix="/api/system", tags=["system"])
Mode = Literal["search", "reasoning_search"]


def _money(value: Decimal | None) -> str | None:
    return None if value is None else to_api_str(value)


# ---- 数据源与能力矩阵（H-11） ------------------------------------------------------------


class FieldOut(BaseModel):
    field: str
    label: str
    provided: bool
    llm_filled: bool  # 缺失时由本地模型补算（B-04）


class PlatformHealthOut(BaseModel):
    platform_code: str
    completed: int
    failed: int
    pending: int
    success_rate: str | None  # x/n：成功 / 已结束；没有结束的子任务时为 null


class ProviderOut(BaseModel):
    name: str
    version: str | None
    fields: list[FieldOut]
    flags: dict[str, bool]
    qps: float
    health_days: int
    health: list[PlatformHealthOut]
    submission_paused: dict[str, Any] | None
    balance: dict[str, Any] | None


@router.get("/providers")
def provider(_owner: OwnerDep, days: int = Query(default=7, ge=1, le=30)) -> ProviderOut:
    """当前 Provider、能力矩阵（哪些字段缺失、哪些由本地模型补算）、近 N 日按平台的子任务成功率。"""
    p = system_admin.provider_info(days)
    return ProviderOut(
        name=p.name, version=p.version, flags=p.flags, qps=p.qps, health_days=days,
        fields=[FieldOut(field=f, label=label, provided=ok, llm_filled=filled) for f, label, ok, filled in p.fields],
        health=[
            PlatformHealthOut(
                platform_code=h.platform_code, completed=h.completed, failed=h.failed, pending=h.pending,
                success_rate=f"{h.completed}/{h.completed + h.failed}" if h.completed + h.failed else None,
            )
            for h in p.health
        ],
        submission_paused=p.submission_paused, balance=p.balance,
    )  # fmt: skip


class MeasureIn(BaseModel):
    platforms: list[str] = Field(min_length=1, max_length=20)
    modes: list[Mode] = Field(default_factory=lambda: ["search", "reasoning_search"], min_length=1)


class JobOut(BaseModel):
    task_id: uuid.UUID


@router.post("/providers/measure-price", status_code=202)
def measure(body: MeasureIn, _owner: OwnerDep, actor: ActorDep) -> JobOut:
    """★ 单价实测（异步）：每个平台 × 模式跑一条样本，按实际扣费更新单价表。**会产生真实费用**，不计入客户成本。"""
    known = {p.code for p in system_admin.platforms()}
    if unknown := sorted(set(body.platforms) - known):
        raise Unprocessable(f"未知平台：{'、'.join(unknown)}")
    job = jobs.create("price_measure", workspace_id=None, created_by=actor.user_id,
                      params={"platforms": body.platforms, "modes": body.modes})  # fmt: skip
    measure_price.delay(job.id, body.platforms, list(body.modes), actor.user_id, actor.email)
    return JobOut(task_id=job.public_id)


class PriceOut(BaseModel):
    platform_code: str
    mode: str
    unit_price: str
    is_default: bool  # 没实测也没手工填，成本预估用的是默认单价
    measured_at: datetime | None
    sample_count: int | None
    note: str | None


def _prices(rows: list[system_admin.PriceRow]) -> list[PriceOut]:
    return [PriceOut(**{**r.__dict__, "unit_price": to_api_str(r.unit_price)}) for r in rows]


@router.get("/price-table")
def price_table(_owner: OwnerDep) -> list[PriceOut]:
    """各平台各模式的单价：所有成本预估的基准。"""
    return _prices(system_admin.price_table())


class PriceIn(BaseModel):
    platform_code: str = Field(min_length=1, max_length=40)
    mode: Mode
    unit_price: Decimal = Field(gt=0, le=100, max_digits=10, decimal_places=4)
    note: str | None = Field(default=None, max_length=200)


class PricesIn(BaseModel):
    items: list[PriceIn] = Field(min_length=1, max_length=200)


@router.put("/price-table")
def update_price_table(body: PricesIn, _owner: OwnerDep, actor: ActorDep) -> list[PriceOut]:
    """手工修正单价（如供应商调价）；改动前后的值进审计日志。"""
    return _prices(system_admin.update_prices([i.model_dump() for i in body.items], actor))


# ---- 口径变更登记（D-07、H-12） -------------------------------------------------------------


class MetricBreakOut(BaseModel):
    date: date
    label: str
    created_at: datetime | None
    created_by: str | None


class MetricBreakIn(BaseModel):
    date: date
    label: str = Field(min_length=1, max_length=200)


def _breaks() -> list[MetricBreakOut]:
    return [MetricBreakOut(date=i["date"], label=i.get("label") or "", created_at=i.get("created_at"),
                           created_by=i.get("created_by")) for i in system_admin.metric_breaks()]  # fmt: skip


@router.get("/metric-breaks")
def metric_breaks(_owner: OwnerDep) -> list[MetricBreakOut]:
    """口径变更（指标定义、判定逻辑升级）：所有客户的趋势图在这些日期标断层。

    换 Provider / 版本、开始补算由系统自动识别，不用登记。
    """
    return _breaks()


@router.post("/metric-breaks", status_code=201)
def add_metric_break(body: MetricBreakIn, _owner: OwnerDep, actor: ActorDep) -> list[MetricBreakOut]:
    system_admin.add_metric_break(body.date, body.label, actor)
    return _breaks()


@router.delete("/metric-breaks/{break_date}", status_code=204)
def remove_metric_break(_owner: OwnerDep, actor: ActorDep, break_date: date = Path()) -> None:
    system_admin.remove_metric_break(break_date, actor)


# ---- 系统健康（H-18） -------------------------------------------------------------------------


class CheckOut(BaseModel):
    key: str
    title: str
    status: Literal["ok", "warn", "error"]
    detail: str
    value: float | None


class HealthOut(BaseModel):
    checked_at: datetime
    checks: list[CheckOut]


@router.get("/health")
def system_health(_owner: OwnerDep) -> HealthOut:
    """磁盘、内存、数据库、Redis 与队列、轮询与提交。备份与计划任务是否按时执行由外部心跳服务盯着。"""
    return HealthOut(checked_at=utcnow(), checks=[CheckOut(**c.__dict__) for c in health.checks()])


# ---- 字典（H-19） --------------------------------------------------------------------------------

CODE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


class DictPlatformOut(BaseModel):
    code: str
    name: str
    is_mobile: bool
    supports_reasoning: bool
    is_enabled: bool
    sort_order: int


class DictPlatformIn(BaseModel):
    code: str = Field(pattern=CODE.pattern)
    name: str = Field(min_length=1, max_length=40)
    is_mobile: bool = False
    supports_reasoning: bool = True
    is_enabled: bool = True
    sort_order: int = Field(default=100, ge=0, le=10000)


class DictPlatformPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    is_mobile: bool | None = None
    supports_reasoning: bool | None = None
    is_enabled: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=10000)


@router.get("/dicts/platforms")
def dict_platforms(_owner: OwnerDep) -> list[DictPlatformOut]:
    """全部平台（含停用的）。停用的平台不再出现在监测配置的可选项里，历史数据不受影响。"""
    return [DictPlatformOut.model_validate(p, from_attributes=True) for p in system_admin.platforms()]


@router.post("/dicts/platforms", status_code=201)
def create_platform(body: DictPlatformIn, _owner: OwnerDep, actor: ActorDep) -> DictPlatformOut:
    """供应商新增平台时登记（代码须与供应商一致）。"""
    return DictPlatformOut.model_validate(system_admin.create_platform(body.model_dump(), actor), from_attributes=True)


PlatformCode = Annotated[str, Path(max_length=40)]


@router.patch("/dicts/platforms/{code}")
def update_platform(body: DictPlatformPatch, _owner: OwnerDep, actor: ActorDep, code: PlatformCode) -> DictPlatformOut:
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    return DictPlatformOut.model_validate(system_admin.update_platform(code, changes, actor), from_attributes=True)


class Region(BaseModel):
    code: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=40)


class RegionsIn(BaseModel):
    items: list[Region] = Field(max_length=1000)

    @field_validator("items")
    @classmethod
    def unique_codes(cls, v: list[Region]) -> list[Region]:
        if len({r.code for r in v}) != len(v):
            raise ValueError("地域代码重复")
        return v


@router.get("/dicts/regions")
def regions(_owner: OwnerDep) -> list[Region]:
    """监测地域（regionCode）列表：监测配置里选地域用。"""
    return [Region(**r) for r in system_admin.dict_items(system_admin.DICT_REGIONS)]


@router.put("/dicts/regions")
def put_regions(body: RegionsIn, _owner: OwnerDep, actor: ActorDep) -> list[Region]:
    items = [r.model_dump() for r in body.items]
    system_admin.put_dict(system_admin.DICT_REGIONS, items, actor, "监测地域字典（H-19）")
    return body.items


class IndustriesIn(BaseModel):
    items: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(max_length=500)


@router.get("/dicts/industries")
def industries(_owner: OwnerDep) -> list[str]:
    """行业分类：客户资料里选行业用。"""
    return [str(x) for x in system_admin.dict_items(system_admin.DICT_INDUSTRIES)]


@router.put("/dicts/industries")
def put_industries(body: IndustriesIn, _owner: OwnerDep, actor: ActorDep) -> list[str]:
    items = list(dict.fromkeys(i.strip() for i in body.items if i.strip()))
    return system_admin.put_dict(system_admin.DICT_INDUSTRIES, items, actor, "行业分类字典（H-19）")


# ---- 成本 / 服务费占比（C-08） ------------------------------------------------------------------


class CostRowOut(BaseModel):
    workspace_id: int
    workspace_name: str
    status: str
    geo_calls: int
    geo_cost: str
    llm_calls: int
    llm_cost: str
    total: str
    service_fee: str | None
    projected: str  # 当月按已过天数外推到月底
    ratio: str | None  # 预计成本 / 服务费，两个金额都给出，前端自己算百分比与展示 x/n
    verdict: Literal["loss", "thin", "ok", "no_fee"]


class CostSummaryOut(BaseModel):
    month: date
    elapsed_days: int
    days_in_month: int
    rows: list[CostRowOut]
    total_cost: str
    total_fee: str


@router.get("/cost/summary")
def cost_summary(_owner: OwnerDep, month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$")) -> CostSummaryOut:
    """按客户拆分监测与大模型成本，对比月服务费，标出亏钱（预计成本 ≥ 服务费）与利润偏薄（≥ 一半）的客户。"""
    target = date.fromisoformat(f"{month}-01") if month else None
    r = system_admin.cost_summary(target)
    return CostSummaryOut(
        month=r.month, elapsed_days=r.elapsed_days, days_in_month=r.days_in_month,
        rows=[
            CostRowOut(
                workspace_id=x.workspace_id, workspace_name=x.workspace_name, status=x.status, geo_calls=x.geo_calls,
                geo_cost=to_api_str(x.geo_cost), llm_calls=x.llm_calls, llm_cost=to_api_str(x.llm_cost),
                total=to_api_str(x.total), service_fee=_money(x.service_fee), projected=to_api_str(x.projected),
                ratio=f"{to_api_str(x.projected)}/{to_api_str(x.service_fee)}" if x.service_fee else None,
                verdict=x.verdict,
            )
            for x in r.rows
        ],
        total_cost=to_api_str(sum((x.total for x in r.rows), Decimal(0))),
        total_fee=to_api_str(sum((x.service_fee or Decimal(0) for x in r.rows), Decimal(0))),
    )  # fmt: skip


# ---- 大模型路由与用量 -------------------------------------------------------------------------------


class LlmRouteOut(BaseModel):
    task_type: str
    provider: str
    model: str
    fallback_provider: str | None
    fallback_model: str | None
    max_tokens: int | None
    options: dict[str, Any] | None
    prompt_versions: list[str]  # 启用中的版本（多个时按 A/B 权重分流），形如 v1 或 v2:30


@router.get("/llm-routes")
def llm_routes(_owner: OwnerDep) -> list[LlmRouteOut]:
    """任务 → 模型路由（M3 只读；在线修改随 M4 的 H-14）。"""
    out = []
    for r in system_admin.llm_routes():
        rt = r.route
        versions = [v if len(r.prompt_versions) == 1 else f"{v}:{w}" for v, w in r.prompt_versions]
        out.append(LlmRouteOut(task_type=rt.task_type, provider=rt.provider, model=rt.model,
                               fallback_provider=rt.fallback_provider, fallback_model=rt.fallback_model,
                               max_tokens=rt.max_tokens, options=rt.options, prompt_versions=versions))  # fmt: skip
    return out


class LlmUsageRow(BaseModel):
    task_type: str
    provider: str | None
    model: str | None
    calls: int
    ok: int
    failed: int
    input_tokens: int
    output_tokens: int
    cost: str
    avg_latency_ms: int | None


class LlmUsageOut(BaseModel):
    days: int
    rows: list[LlmUsageRow]
    total_cost: str
    total_calls: int


@router.get("/llm-usage")
def llm_usage(_owner: OwnerDep, days: int = Query(default=30, ge=1, le=90)) -> LlmUsageOut:
    """按任务 × 模型的调用次数、失败数、token 与成本（每次尝试都算，含重试与切备用模型）。"""
    rows = system_admin.llm_usage(days)
    return LlmUsageOut(
        days=days, rows=[LlmUsageRow(**{**r.__dict__, "cost": to_api_str(r.cost)}) for r in rows],
        total_cost=to_api_str(sum((r.cost for r in rows), Decimal(0))), total_calls=sum(r.calls for r in rows),
    )  # fmt: skip
