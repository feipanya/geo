"""大模型网关（《开发执行方案》§4.1）：所有 LLM 调用只走 run()。

依次：① 路由（llm_route_config）② 取启用中的 prompt（多个版本按 ab_weight 分流；版本绑定了模型时
用它作主模型，H-15）③ 渲染（必填校验、截断、空变量整行省略）④ 调用：一律非流式；可重试的错误
（超时、限流、5xx、断网）同一模型再试 1 次，仍失败或被拒答就切备用模型 ⑤ 分析类任务按 Schema 校验，
不合格把校验错误附在消息里重试 1 次，仍不合格即失败——不把半残结果交给业务 ⑥ 每次尝试写 llm_call_log；
有 token 消耗的写 cost_record（source='llm'）并计入日汇总，与监测成本进同一个成本中心（C-09）。

事务纪律：读路由与 prompt、写日志都是短事务，调用模型期间不持有任何数据库连接（《部署与运维方案》§3.1）。
"""

import json
import time
from collections import Counter
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.core.logging import get_logger
from app.core.timeutil import biz_date, utcnow
from app.db.models import CostRecord, DailyCostSummary, LlmCallLog, LlmRouteConfig, PromptTemplate, SystemSetting
from app.db.session import system_session
from app.llm import prompts
from app.llm.adapters import get_adapter
from app.llm.base import (
    EmbedResponse,
    LLMError,
    LLMFailed,
    LLMNotConfigured,
    LLMRefusal,
    LLMRequest,
    LLMResponse,
)
from app.llm.schemas import structured_schema

log = get_logger(__name__)
DEFAULT_MAX_TOKENS = 8000
PRICES_KEY = "llm_prices"
FOUR = Decimal("0.0001")


@dataclass(frozen=True)
class Target:
    provider: str
    model: str


@dataclass(frozen=True)
class Route:
    task_type: str
    primary: Target
    fallback: Target | None
    max_tokens: int
    temperature: float | None
    options: dict[str, Any]


@dataclass
class LLMResult:
    task_type: str
    text: str
    data: BaseModel | None  # 分析类任务：通过校验的结构化结果
    provider: str
    model: str
    prompt_version: str
    input_tokens: int  # 本次 run 全部尝试的合计
    output_tokens: int
    cost: Decimal | None  # 人民币；单价没配时为 None
    attempts: int
    fallback_used: bool
    tool_calls: dict[str, int] = field(default_factory=dict)  # 服务端工具调用次数，如联网搜索


# ---- 配置读取 -------------------------------------------------------------------


def load_route(task_type: str) -> Route:
    with system_session() as s:
        row = s.scalar(select(LlmRouteConfig).where(LlmRouteConfig.task_type == task_type))
    if row is None:
        raise LLMNotConfigured(f"任务 {task_type} 没有模型路由（llm_route_config）")
    fallback = (
        Target(row.fallback_provider, row.fallback_model) if row.fallback_provider and row.fallback_model else None
    )
    return Route(
        task_type=task_type, primary=Target(row.provider, row.model), fallback=fallback,
        max_tokens=row.max_tokens or DEFAULT_MAX_TOKENS,
        temperature=float(row.temperature) if row.temperature is not None else None, options=dict(row.options or {}),
    )  # fmt: skip


def load_prompt(task_type: str) -> tuple[prompts.Prompt, Target | None]:
    """按 ab_weight 抽一个启用版本；版本绑定了模型（H-15 A/B）时一并返回，作为这次调用的主模型。"""
    with system_session() as s:
        rows = s.execute(
            select(
                PromptTemplate.version, PromptTemplate.content, PromptTemplate.ab_weight,
                PromptTemplate.provider, PromptTemplate.model,
            ).where(PromptTemplate.task_type == task_type, PromptTemplate.is_active)
        ).all()  # fmt: skip
    if not rows:
        raise LLMNotConfigured(f"任务 {task_type} 没有启用的 prompt：先跑 python -m app.cli sync-prompts")
    version, content = prompts.pick([(v, c, w) for v, c, w, _, _ in rows])
    provider, model = next((p, m) for v, _, _, p, m in rows if v == version)
    return prompts.parse(content), Target(provider, model) if provider and model else None


def load_prices() -> dict[str, Any]:
    with system_session() as s:
        row = s.get(SystemSetting, PRICES_KEY)
        return dict(row.value) if row else {}


def price_of(
    prices: dict[str, Any], provider: str, model: str, input_tokens: int, output_tokens: int
) -> Decimal | None:
    """按每百万 token 的单价算成本，外币按 fx 折人民币；没配单价返回 None（并在日志里提醒）。"""
    item = (prices.get("models") or {}).get(f"{provider}/{model}")
    if not item:
        return None
    rate = Decimal(str((prices.get("fx") or {}).get(item.get("currency", "CNY"), "1")))
    raw = (Decimal(str(item["input"])) * input_tokens + Decimal(str(item["output"])) * output_tokens) / Decimal(10**6)
    return (raw * rate).quantize(FOUR, rounding=ROUND_HALF_UP)


# ---- 记账 ----------------------------------------------------------------------


def _record(*, task_type: str, target: Target, prompt_version: str | None, usage: tuple[int, int] | None,
            cost: Decimal | None, latency_ms: int, status: str, error: str | None, workspace_id: int | None,
            ref: tuple[str, int] | None) -> None:  # fmt: skip
    today = biz_date()
    with system_session() as s, s.begin():
        s.add(LlmCallLog(
            run_date=today, workspace_id=workspace_id, task_type=task_type, provider=target.provider,
            model=target.model, prompt_version=prompt_version, input_tokens=usage[0] if usage else None,
            output_tokens=usage[1] if usage else None, cost=cost, latency_ms=latency_ms, status=status,
            error=(error or "")[:2000] or None, ref_type=ref[0] if ref else None, ref_id=ref[1] if ref else None,
        ))  # fmt: skip
        if cost is None or workspace_id is None:
            return
        s.add(CostRecord(
            workspace_id=workspace_id, run_date=today, source="llm", provider=target.provider, model=target.model,
            ref_type=ref[0] if ref else task_type, ref_id=ref[1] if ref else None, amount=cost,
            input_tokens=usage[0] if usage else None, output_tokens=usage[1] if usage else None,
        ))  # fmt: skip
        stmt = insert(DailyCostSummary).values(
            workspace_id=workspace_id, stat_date=today, source="llm", call_count=1, total_amount=cost,
            updated_at=utcnow(),
        )  # fmt: skip
        s.execute(stmt.on_conflict_do_update(
            index_elements=["workspace_id", "stat_date", "source"],
            set_={"call_count": DailyCostSummary.call_count + 1,
                  "total_amount": DailyCostSummary.total_amount + stmt.excluded.total_amount, "updated_at": utcnow()},
        ))  # fmt: skip


# ---- 主流程 --------------------------------------------------------------------


def _last_json_object(text: str) -> Any:
    """取文本里最后一个完整的 JSON 对象：联网搜索的任务不能用结构化输出，模型偶尔会在 JSON 前后写几句话。"""
    decoder = json.JSONDecoder()
    found, i = None, text.find("{")
    while i != -1:
        try:
            obj, end = decoder.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(obj, dict):
            found = obj
        i = text.find("{", end)
    if found is None:
        raise ValueError("输出里没有 JSON 对象")
    return found


def _parse(text: str, schema: type[BaseModel]) -> BaseModel:
    raw = text.strip()
    if raw.startswith("```"):  # 兼容接口偶尔会包一层代码块
        raw = raw.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(raw)
    except ValueError:
        data = _last_json_object(raw)
    return schema.model_validate(data)


def tool_cost(prices: dict[str, Any], provider: str, tool_calls: dict[str, int]) -> Decimal | None:
    """服务端工具按次计费（llm_prices.tools，如联网搜索每次 $0.01）；任一工具没配单价返回 None。"""
    total = Decimal(0)
    for name, n in tool_calls.items():
        item = (prices.get("tools") or {}).get(f"{provider}/{name}")
        if not item:
            return None
        rate = Decimal(str((prices.get("fx") or {}).get(item.get("currency", "CNY"), "1")))
        total += Decimal(str(item["per_call"])) * n * rate
    return total.quantize(FOUR, rounding=ROUND_HALF_UP)


def run(
    task_type: str,
    variables: dict[str, Any],
    *,
    schema: type[BaseModel] | None = None,
    workspace_id: int | None = None,
    ref: tuple[str, int] | None = None,
) -> LLMResult:
    route = load_route(task_type)
    prompt, bound = load_prompt(task_type)
    text = prompts.render(prompt, variables)
    json_schema = structured_schema(schema) if schema is not None else None
    prices = load_prices()
    totals = [0, 0]
    total_cost: Decimal | None = None
    attempts = 0
    last_error = "未调用"
    primary = bound or route.primary  # 绑定了模型的 prompt 版本用自己的模型，备用模型仍按路由
    targets = [primary] + ([route.fallback] if route.fallback and route.fallback != primary else [])
    tools_used: Counter[str] = Counter()

    def account(target: Target, usage: tuple[int, int] | None, status: str, error: str | None, started: float,
                tool_calls: dict[str, int] | None = None):  # fmt: skip
        nonlocal total_cost
        cost = price_of(prices, target.provider, target.model, *usage) if usage else None
        if tool_calls:
            tools_used.update(tool_calls)
            extra = tool_cost(prices, target.provider, tool_calls)
            if extra is None:
                log.warning("llm_tool_price_missing", provider=target.provider, tools=sorted(tool_calls))
            elif cost is not None:
                cost += extra
        if usage:
            totals[0] += usage[0]
            totals[1] += usage[1]
            if cost is None:
                log.warning("llm_price_missing", provider=target.provider, model=target.model)
            else:
                total_cost = (total_cost or Decimal(0)) + cost
        latency = int((time.monotonic() - started) * 1000)
        _record(task_type=task_type, target=target, prompt_version=prompt.version, usage=usage, cost=cost,
                latency_ms=latency, status=status, error=error, workspace_id=workspace_id, ref=ref)  # fmt: skip
        log.info("external_call", target="llm", endpoint=task_type, provider=target.provider, model=target.model,
                 latency_ms=latency, status=status, cost=str(cost) if cost is not None else None,
                 ref=f"{ref[0]}:{ref[1]}" if ref else None)  # fmt: skip

    for index, target in enumerate(targets):
        try:
            adapter = get_adapter(target.provider)
        except LLMNotConfigured as exc:
            last_error = str(exc)
            continue
        messages: list[dict[str, str]] = [{"role": "user", "content": text}]
        tries = 0
        corrected = False
        while True:
            req = LLMRequest(
                model=target.model, messages=tuple(messages), max_tokens=route.max_tokens,
                temperature=route.temperature, options=route.options, json_schema=json_schema,
                meta={"task_type": task_type, "variables": variables},
            )  # fmt: skip
            attempts += 1
            tries += 1
            started = time.monotonic()
            try:
                resp: LLMResponse = adapter.complete(req)
            except LLMRefusal as exc:
                account(target, exc.usage, "refused", str(exc), started)
                last_error = str(exc)
                break  # 拒答：同一模型重试没有意义，换备用模型
            except LLMError as exc:
                account(target, exc.usage, "error", str(exc), started)
                last_error = str(exc)
                if exc.retryable and tries < 2:
                    continue
                break
            usage = (resp.input_tokens, resp.output_tokens)
            if schema is None:
                account(target, usage, "ok", None, started, resp.tool_calls)
                return _result(task_type, resp, None, target, prompt, totals, total_cost, attempts, index > 0,
                               dict(tools_used))  # fmt: skip
            try:
                data = _parse(resp.text, schema)
            except (ValueError, ValidationError) as exc:
                problem = str(exc)[:1500]
                account(target, usage, "invalid", problem, started, resp.tool_calls)
                if corrected:
                    raise LLMFailed(f"{task_type} 输出两次都不符合格式：{problem}") from exc
                corrected = True  # 把校验错误附在消息里，同一模型重试一次
                fix = f"上面的输出不符合要求的 JSON 格式：{problem}\n请只输出符合格式的 JSON，不要任何其他文字。"
                messages += [{"role": "assistant", "content": resp.text or "（空）"}, {"role": "user", "content": fix}]
                continue
            account(target, usage, "ok", None, started, resp.tool_calls)
            return _result(task_type, resp, data, target, prompt, totals, total_cost, attempts, index > 0,
                           dict(tools_used))  # fmt: skip
    raise LLMFailed(f"{task_type} 调用失败（主模型与备用模型都没成功）：{last_error}")


# ---- Embedding（《开发执行方案》§4.3） -----------------------------------------------

EMBED_DIM = 1024  # 与 kb_chunk.embedding vector(1024) 一致；换维度要走迁移
EMBED_BATCH = 10  # 百炼 text-embedding-v3 单次最多 10 条


@dataclass
class EmbedResult:
    vectors: list[list[float]]
    model_id: str  # provider/model，写进 kb_chunk.embedding_model
    input_tokens: int
    cost: Decimal | None


def embedding_model_id() -> str | None:
    """当前生效的 embedding 模型（provider/model）；None = 没配，检索退化为关键词。Mock 后端总是可用。"""
    settings = get_settings()
    if settings.effective_llm_backend == "mock":
        return f"mock/{settings.embedding_model}"
    if not settings.embedding_provider:
        return None
    return f"{settings.embedding_provider}/{settings.embedding_model}"


def _embed_adapter(provider: str):
    settings = get_settings()
    if provider == "mock":
        from app.llm.adapters.mock import MockLLM

        return MockLLM()
    endpoint = settings.llm_openai_compat.get(provider)
    if endpoint is None:
        raise LLMNotConfigured(f"EMBEDDING_PROVIDER={provider}，但 LLM_OPENAI_COMPAT 里没有它的地址与密钥")
    from app.llm.adapters.openai_compat import OpenAICompatAdapter

    return OpenAICompatAdapter(endpoint.base_url, endpoint.api_key.get_secret_value(), settings.llm_timeout_seconds)


def embed(texts: list[str], *, workspace_id: int | None = None, ref: tuple[str, int] | None = None) -> EmbedResult:
    """分批调用，每批可重试的错误再试一次；整次调用记一条 llm_call_log（task_type='embed'）与成本。
    任一批最终失败即整体失败（LLMFailed），不返回半截结果。调用期间不持有数据库连接。"""
    model_id = embedding_model_id()
    if model_id is None:
        raise LLMNotConfigured("没有配置 EMBEDDING_PROVIDER，知识库检索按关键词进行")
    provider, model = model_id.split("/", 1)
    target = Target(provider, model)
    adapter = _embed_adapter(provider)
    started = time.monotonic()
    vectors: list[list[float]] = []
    tokens = 0

    def record(status: str, error: str | None) -> Decimal | None:
        cost = price_of(load_prices(), provider, model, tokens, 0) if tokens else None
        if tokens and cost is None and provider != "mock":
            log.warning("llm_price_missing", provider=provider, model=model)
        _record(task_type="embed", target=target, prompt_version=None, usage=(tokens, 0), cost=cost,
                latency_ms=int((time.monotonic() - started) * 1000), status=status, error=error,
                workspace_id=workspace_id, ref=ref)  # fmt: skip
        return cost

    for i in range(0, len(texts), EMBED_BATCH):
        batch = texts[i : i + EMBED_BATCH]
        resp: EmbedResponse | None = None
        for attempt in (1, 2):
            try:
                resp = adapter.embed(model, batch, EMBED_DIM)
                break
            except LLMError as exc:
                if exc.retryable and attempt == 1:
                    continue
                record("error", str(exc))
                raise LLMFailed(f"embedding 调用失败：{exc}") from exc
        assert resp is not None
        tokens += resp.input_tokens
        if len(resp.vectors) != len(batch) or any(len(v) != EMBED_DIM for v in resp.vectors):
            problem = f"返回 {len(resp.vectors)} 条向量（应为 {len(batch)} 条、每条 {EMBED_DIM} 维）"
            record("invalid", problem)
            raise LLMFailed(f"embedding 返回不符合要求：{problem}")
        vectors.extend(resp.vectors)
    cost = record("ok", None) if texts else None
    return EmbedResult(vectors, model_id, tokens, cost)


def _result(task_type, resp, data, target, prompt, totals, cost, attempts, fallback_used, tool_calls) -> LLMResult:
    return LLMResult(
        task_type=task_type, text=resp.text, data=data, provider=target.provider, model=resp.model,
        prompt_version=prompt.version, input_tokens=totals[0], output_tokens=totals[1], cost=cost, attempts=attempts,
        fallback_used=fallback_used, tool_calls=tool_calls,
    )  # fmt: skip


# ---- 冒烟（部署后 python -m app.cli llm-smoke） ----------------------------------------


@dataclass
class SmokeResult:
    task_type: str
    provider: str
    model: str
    ok: bool
    latency_ms: int
    input_tokens: int
    output_tokens: int
    cost: Decimal | None
    error: str | None


def smoke() -> list[SmokeResult]:
    """每个已配置路由的主模型各调用一次最小请求，验证密钥、网络与计费配置。不重试、不降级。"""
    with system_session() as s:
        tasks = list(s.scalars(select(LlmRouteConfig.task_type).order_by(LlmRouteConfig.task_type)))
    prices = load_prices()
    out = []
    for task_type in tasks:
        route = load_route(task_type)
        target = route.primary
        started = time.monotonic()
        try:
            resp = get_adapter(target.provider).complete(LLMRequest(
                model=target.model, messages=({"role": "user", "content": "只回复两个字母：OK"},), max_tokens=1024,
                options={k: v for k, v in route.options.items() if k == "effort"}, meta={"task_type": "smoke"},
            ))  # fmt: skip
        except LLMError as exc:
            latency = int((time.monotonic() - started) * 1000)
            _record(task_type=f"smoke:{task_type}", target=target, prompt_version=None, usage=exc.usage, cost=None,
                    latency_ms=latency, status="error", error=str(exc), workspace_id=None, ref=None)  # fmt: skip
            out.append(SmokeResult(task_type, target.provider, target.model, False, latency, 0, 0, None, str(exc)))
            continue
        latency = int((time.monotonic() - started) * 1000)
        cost = price_of(prices, target.provider, target.model, resp.input_tokens, resp.output_tokens)
        _record(task_type=f"smoke:{task_type}", target=target, prompt_version=None,
                usage=(resp.input_tokens, resp.output_tokens), cost=cost, latency_ms=latency, status="ok", error=None,
                workspace_id=None, ref=None)  # fmt: skip
        out.append(SmokeResult(task_type, target.provider, resp.model, True, latency, resp.input_tokens,
                               resp.output_tokens, cost, None))  # fmt: skip
    if (model_id := embedding_model_id()) is not None:  # 向量检索配了才测；没配是正常状态（退化为关键词检索）
        provider, model = model_id.split("/", 1)
        started = time.monotonic()
        try:
            r = embed(["冒烟测试"])
        except LLMError as exc:
            out.append(SmokeResult("embed", provider, model, False, int((time.monotonic() - started) * 1000), 0, 0,
                                   None, str(exc)))  # fmt: skip
        else:
            out.append(SmokeResult("embed", provider, model, True, int((time.monotonic() - started) * 1000),
                                   r.input_tokens, 0, r.cost, None))  # fmt: skip
    return out
