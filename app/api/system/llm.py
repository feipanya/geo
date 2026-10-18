"""大模型配置（仅 owner，《API 接口规范》§8）：路由（H-14）、prompt 版本与 A/B（H-13 / H-15）、单价、用量。

- 在线编辑 prompt = 新建版本（服务端顺延版本号），不原地修改；启用 / 分流 / 回滚是单独的动作
- 同一任务至少保留一个启用版本；「只用这一版」= 回滚
- 路由与版本绑定的模型必须在单价表里有价，否则成本中心记不了账
- 每次变更写审计日志
"""

from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import ActorDep, OwnerDep
from app.core.money import to_api_str
from app.services import llm_admin, system_admin

router = APIRouter(prefix="/api/system", tags=["system"])
PromptId = Annotated[int, Path(ge=1)]
TaskType = Annotated[str, Path(min_length=1, max_length=60)]
Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._:-]+$")]


# ---- 路由（H-14） -----------------------------------------------------------------------------


class LlmRouteOut(BaseModel):
    task_type: str
    provider: str
    model: str
    fallback_provider: str | None
    fallback_model: str | None
    max_tokens: int | None
    temperature: float | None
    options: dict[str, Any] | None
    prompt_versions: list[str]  # 启用中的版本（多个时按 A/B 权重分流），形如 v1 或 v2:30


@router.get("/llm-routes")
def llm_routes(_owner: OwnerDep) -> list[LlmRouteOut]:
    """任务 → 模型路由。"""
    out = []
    for r in system_admin.llm_routes():
        rt = r.route
        versions = [v if len(r.prompt_versions) == 1 else f"{v}:{w}" for v, w in r.prompt_versions]
        out.append(LlmRouteOut(task_type=rt.task_type, provider=rt.provider, model=rt.model,
                               fallback_provider=rt.fallback_provider, fallback_model=rt.fallback_model,
                               max_tokens=rt.max_tokens,
                               temperature=float(rt.temperature) if rt.temperature is not None else None,
                               options=rt.options, prompt_versions=versions))  # fmt: skip
    return out


class WebSearchOption(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_uses: int = Field(ge=1, le=10)


class RouteOptions(BaseModel):
    """适配器认的参数：思考深浅、联网搜索次数（方向分析用）。不认识的键直接拒绝，免得填了以为生效。"""

    model_config = ConfigDict(extra="forbid")
    effort: Literal["low", "medium", "high"] | None = None
    web_search: WebSearchOption | None = None


class RouteIn(BaseModel):
    provider: Name
    model: Name
    fallback_provider: Name | None = None
    fallback_model: Name | None = None
    max_tokens: int | None = Field(default=None, ge=256, le=64000)
    temperature: Decimal | None = Field(default=None, ge=0, le=1, max_digits=3, decimal_places=2)
    options: RouteOptions = Field(default_factory=RouteOptions)


@router.put("/llm-routes/{task_type}")
def update_llm_route(body: RouteIn, task_type: TaskType, _owner: OwnerDep, actor: ActorDep) -> list[LlmRouteOut]:
    """改主 / 备模型与参数（H-14）。只能改已有任务的路由；模型须在单价表里有价。"""
    values = body.model_dump(exclude={"options"})
    values["options"] = body.options.model_dump(exclude_none=True) or None
    llm_admin.update_route(task_type, values, actor)
    return llm_routes(_owner)


# ---- 单价（路由与 A/B 用到的模型要先有价） ---------------------------------------------------------


class ModelPriceOut(BaseModel):
    key: str  # provider/model
    input: str  # 每百万 token
    output: str
    currency: str


class ModelPriceIn(BaseModel):
    provider: Name
    model: Name
    input: Decimal = Field(ge=0, le=10000, max_digits=12, decimal_places=4, description="每百万输入 token")
    output: Decimal = Field(ge=0, le=10000, max_digits=12, decimal_places=4, description="每百万输出 token")
    currency: Literal["CNY", "USD"] = "CNY"


def _model_prices() -> list[ModelPriceOut]:
    return [
        ModelPriceOut(key=k, input=str(v.get("input")), output=str(v.get("output")), currency=v.get("currency", "CNY"))
        for k, v in sorted(llm_admin.model_prices().items())
    ]


@router.get("/llm-prices")
def llm_prices(_owner: OwnerDep) -> list[ModelPriceOut]:
    return _model_prices()


@router.put("/llm-prices")
def upsert_llm_price(body: ModelPriceIn, _owner: OwnerDep, actor: ActorDep) -> list[ModelPriceOut]:
    """新增或改一个模型的单价；汇率与联网搜索的按次单价不在这里改。"""
    llm_admin.upsert_model_price(f"{body.provider}/{body.model}", body.input, body.output, body.currency, actor)
    return _model_prices()


# ---- prompt 版本（H-13）与 A/B（H-15） ---------------------------------------------------------


class PromptVersionOut(BaseModel):
    id: int
    task_type: str
    version: str
    is_active: bool
    ab_weight: int
    provider: str | None
    model: str | None
    note: str | None
    created_at: str
    created_by: str | None
    reviewed: int = Field(description="文章生成：近 90 天的审核决定数（跨全部客户）")
    rejected: int
    reject_rate: float | None = Field(description="rejected / reviewed；没有审核记录为 null")
    avg_chars_changed: float | None
    reference_only: bool = Field(description="审核样本少于 20 次，打回率与修改量只作参考")
    calls: int = Field(description="近 30 天的调用（每次尝试都算）")
    failed: int
    avg_cost: str | None = Field(description="成功调用的平均成本（元）")


class PromptDetail(PromptVersionOut):
    content: str


def _version_out(r: llm_admin.VersionRow) -> PromptVersionOut:
    t = r.template
    return PromptVersionOut(
        id=t.id, task_type=t.task_type, version=t.version, is_active=t.is_active, ab_weight=t.ab_weight,
        provider=t.provider, model=t.model, note=t.note, created_at=t.created_at.isoformat(), created_by=r.created_by,
        reviewed=r.reviewed, rejected=r.rejected, reject_rate=round(r.rejected / r.reviewed, 3) if r.reviewed else None,
        avg_chars_changed=r.avg_chars_changed, reference_only=r.reviewed < llm_admin.MIN_REVIEW_SAMPLES,
        calls=r.calls, failed=r.failed, avg_cost=to_api_str(r.avg_cost) if r.avg_cost is not None else None,
    )  # fmt: skip


@router.get("/prompts")
def list_prompts(
    _owner: OwnerDep, task_type: Annotated[str | None, Query(max_length=60)] = None
) -> list[PromptVersionOut]:
    """各任务的版本（新的在前），带启用状态、分流权重、绑定模型与效果指标。"""
    return [_version_out(r) for r in llm_admin.list_versions(task_type)]


class CompareOut(BaseModel):
    a: PromptVersionOut
    b: PromptVersionOut
    diff: str = Field(description="unified diff，a → b")


@router.get("/prompts/compare")
def compare_prompts(
    _owner: OwnerDep, a: Annotated[int, Query(ge=1)], b: Annotated[int, Query(ge=1)]
) -> CompareOut:  # fmt: skip
    """两版逐行对比（同一任务）。"""
    ta, tb, diff = llm_admin.compare(a, b)
    rows = {r.template.id: r for r in llm_admin.list_versions(ta.task_type)}
    return CompareOut(a=_version_out(rows[ta.id]), b=_version_out(rows[tb.id]), diff=diff)


@router.get("/prompts/{prompt_id}")
def get_prompt(_owner: OwnerDep, prompt_id: PromptId) -> PromptDetail:
    t = llm_admin.get_version(prompt_id)
    row = next(r for r in llm_admin.list_versions(t.task_type) if r.template.id == t.id)
    return PromptDetail(**_version_out(row).model_dump(), content=t.content)


class PromptIn(BaseModel):
    task_type: str = Field(min_length=1, max_length=60)
    content: str = Field(min_length=20, max_length=50000, description="完整内容（含 front matter）；版本号由服务端改写")
    note: str = Field(min_length=1, max_length=500, description="这一版改了什么")
    provider: Name | None = None
    model: Name | None = None


@router.post("/prompts", status_code=201)
def create_prompt(body: PromptIn, _owner: OwnerDep, actor: ActorDep) -> PromptDetail:
    """在线编辑即新建版本（不启用）；可绑定模型做 A/B。"""
    t = llm_admin.create_version(body.task_type, body.content, body.note, actor,
                                 provider=body.provider, model=body.model)  # fmt: skip
    return get_prompt(_owner, t.id)


class ActivateIn(BaseModel):
    ab_weight: int | None = Field(default=None, ge=1, le=100, description="分流权重；不传保持原值")
    exclusive: bool = Field(default=False, description="只用这一版（回滚）：权重 100，停用同任务其余版本")


@router.post("/prompts/{prompt_id}/activate")
def activate_prompt(body: ActivateIn, _owner: OwnerDep, actor: ActorDep, prompt_id: PromptId) -> list[PromptVersionOut]:
    t = llm_admin.get_version(prompt_id)
    llm_admin.set_active(prompt_id, actor, active=True, weight=body.ab_weight, exclusive=body.exclusive)
    return list_prompts(_owner, t.task_type)


@router.post("/prompts/{prompt_id}/deactivate")
def deactivate_prompt(_owner: OwnerDep, actor: ActorDep, prompt_id: PromptId) -> list[PromptVersionOut]:
    t = llm_admin.get_version(prompt_id)
    llm_admin.set_active(prompt_id, actor, active=False)
    return list_prompts(_owner, t.task_type)


# ---- 用量 -------------------------------------------------------------------------------------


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
