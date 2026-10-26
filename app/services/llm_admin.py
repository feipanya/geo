"""大模型配置的运维动作：导入 prompt 基线（sync-prompts）、prompt 版本管理与 A/B（H-13 / H-15）、路由与单价（H-14）。

app/prompts/v{n}/*.md 是基线（进版本库），运行时只读 prompt_template。导入规则：
已存在的 task_type + version 一律跳过、不覆盖（线上可能已在线编辑过）；某个任务还没有任何启用版本时，
把刚导入的版本设为启用。文件格式不对（未声明的变量等）直接报错，不导入半截。
"""

import difflib
import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app.config import get_settings
from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.timeutil import biz_date, utcnow
from app.db.models import AppUser, ArticleReview, LlmCallLog, LlmRouteConfig, PromptTemplate
from app.db.session import system_session
from app.llm import prompts
from app.llm.gateway import PRICES_KEY
from app.services import audit, settings_store
from app.services.audit import Actor


@dataclass
class SyncResult:
    added: list[str]
    skipped: list[str]
    activated: list[str]


def sync_prompts() -> SyncResult:
    parsed = []
    for path in prompts.baseline_files():
        content = path.read_text(encoding="utf-8")
        parsed.append((prompts.parse(content), content))  # 先全部校验通过再写库
    result = SyncResult([], [], [])
    with system_session() as s, s.begin():
        for p, content in parsed:
            key = f"{p.task_type}/{p.version}"
            exists = s.scalar(
                select(PromptTemplate.id).where(
                    PromptTemplate.task_type == p.task_type, PromptTemplate.version == p.version
                )
            )
            if exists:
                result.skipped.append(key)
                continue
            has_active = s.scalar(
                select(PromptTemplate.id).where(PromptTemplate.task_type == p.task_type, PromptTemplate.is_active)
            )
            s.add(PromptTemplate(task_type=p.task_type, version=p.version, content=content, is_active=not has_active))
            s.flush()
            result.added.append(key)
            if not has_active:
                result.activated.append(key)
    return result


# ---- H-13 / H-15：prompt 版本管理与 A/B ------------------------------------------------------

MIN_REVIEW_SAMPLES = 20  # 审核样本少于这个数，打回率只作参考
REVIEW_DAYS = 90
CALL_DAYS = 30
VERSION_LINE = re.compile(r"^version:.*$", re.M)


@dataclass
class VersionRow:
    template: PromptTemplate
    created_by: str | None
    reviewed: int  # 文章生成：近 90 天的审核决定数（跨全部客户）
    rejected: int
    avg_chars_changed: float | None
    calls: int  # 近 30 天的调用（每次尝试都算，含重试）
    failed: int
    avg_cost: Decimal | None  # 成功调用的平均成本


def list_versions(task_type: str | None = None) -> list[VersionRow]:
    since = utcnow() - timedelta(days=REVIEW_DAYS)
    call_since = biz_date() - timedelta(days=CALL_DAYS - 1)
    with system_session() as s:
        q = select(PromptTemplate, AppUser.email).outerjoin(AppUser, AppUser.id == PromptTemplate.created_by)
        if task_type:
            q = q.where(PromptTemplate.task_type == task_type)
        rows = s.execute(q.order_by(PromptTemplate.task_type, PromptTemplate.created_at.desc())).all()
        reviews = {
            v: (n, rej, avg)
            for v, n, rej, avg in s.execute(
                select(
                    ArticleReview.prompt_version, func.count(),
                    func.count().filter(ArticleReview.decision == "rejected"), func.avg(ArticleReview.chars_changed),
                )
                .where(ArticleReview.created_at >= since)
                .group_by(ArticleReview.prompt_version)
            )
        }  # fmt: skip
        calls = {
            (t, v): (n, failed, avg)
            for t, v, n, failed, avg in s.execute(
                select(
                    LlmCallLog.task_type, LlmCallLog.prompt_version, func.count(),
                    func.count().filter(LlmCallLog.status != "ok"),
                    func.avg(LlmCallLog.cost).filter(LlmCallLog.status == "ok"),
                )
                .where(LlmCallLog.run_date >= call_since)
                .group_by(LlmCallLog.task_type, LlmCallLog.prompt_version)
            )
        }  # fmt: skip
        s.expunge_all()
    out = []
    for t, email in rows:
        n, rej, avg = reviews.get(t.version, (0, 0, None)) if t.task_type == "article_gen" else (0, 0, None)
        c, failed, cost = calls.get((t.task_type, t.version), (0, 0, None))
        out.append(VersionRow(
            template=t, created_by=email, reviewed=n, rejected=rej,
            avg_chars_changed=round(float(avg), 1) if avg is not None else None, calls=c, failed=failed,
            avg_cost=Decimal(cost).quantize(Decimal("0.0001")) if cost is not None else None,
        ))  # fmt: skip
    return out


def get_version(prompt_id: int) -> PromptTemplate:
    with system_session() as s:
        t = s.get(PromptTemplate, prompt_id)
        if t is None:
            raise NotFound()
        s.expunge(t)
    return t


def compare(a_id: int, b_id: int) -> tuple[PromptTemplate, PromptTemplate, str]:
    a, b = get_version(a_id), get_version(b_id)
    if a.task_type != b.task_type:
        raise Unprocessable("只能对比同一任务的两个版本")
    diff = difflib.unified_diff(
        a.content.splitlines(), b.content.splitlines(), fromfile=a.version, tofile=b.version, lineterm=""
    )
    return a, b, "\n".join(diff)


def ensure_model(provider: str, model: str) -> None:
    """路由与版本绑定用到的模型：必须在单价表里有价（成本中心要记账）；生产环境还必须已接入。"""
    prices = (settings_store.get(PRICES_KEY) or {}).get("models") or {}
    if f"{provider}/{model}" not in prices:
        raise Unprocessable(f"单价表里没有 {provider}/{model}：先在本页补单价", code="MODEL_UNPRICED")
    settings = get_settings()
    if (
        settings.effective_llm_backend != "mock"
        and provider != "anthropic"
        and provider not in settings.llm_openai_compat
    ):
        raise Unprocessable(f"{provider} 还没接入：服务器 .env 的 LLM_OPENAI_COMPAT 里没有它", code="PROVIDER_MISSING")


def create_version(
    task_type: str, content: str, note: str, actor: Actor, *, provider: str | None = None, model: str | None = None
) -> PromptTemplate:
    """在线编辑 = 新建版本：版本号由服务端顺延，新版本默认不启用（启用 / 分流是单独的动作）。"""
    if (provider is None) != (model is None):
        raise Unprocessable("绑定模型要同时给 provider 与 model")
    if provider and model:
        ensure_model(provider, model)
    content = content.replace("\r\n", "\n")
    with system_session() as s, s.begin():
        versions = list(s.scalars(select(PromptTemplate.version).where(PromptTemplate.task_type == task_type)))
        if not versions:
            raise NotFound("这个任务还没有任何 prompt 版本")
        n = max((int(v[1:]) for v in versions if re.fullmatch(r"v\d+", v)), default=0) + 1
        version = f"v{n}"
        if not VERSION_LINE.search(content.split("---", 2)[1] if content.startswith("---") else ""):
            raise Unprocessable("prompt 缺少 front matter 的 version 行")
        head, sep, body = content.partition("\n---")  # 只改 front matter 里的 version 行
        content = VERSION_LINE.sub(f"version: {version}", head, count=1) + sep + body
        try:
            parsed = prompts.parse(content)
        except prompts.PromptError as exc:
            raise Unprocessable(str(exc), code="BAD_PROMPT") from exc
        if parsed.task_type != task_type:
            raise Unprocessable(f"front matter 的 task 是 {parsed.task_type}，不能改任务", code="BAD_PROMPT")
        t = PromptTemplate(task_type=task_type, version=version, content=content, is_active=False,
                           provider=provider, model=model, note=note.strip(), created_by=actor.user_id)  # fmt: skip
        s.add(t)
        s.flush()
        s.expunge(t)
    bound = f"{provider}/{model}" if model else None
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="prompt_template", object_id=t.id,
                 detail={"created": f"{task_type}/{version}", "model": bound})  # fmt: skip
    return t


def set_active(
    prompt_id: int, actor: Actor, *, active: bool, weight: int | None = None, exclusive: bool = False
) -> None:
    """启用（带分流权重）/ 停用。exclusive = 只用这一版（回滚）。同一任务至少保留一个启用版本。"""
    with system_session() as s, s.begin():
        t = s.get(PromptTemplate, prompt_id)
        if t is None:
            raise NotFound()
        siblings = list(
            s.scalars(select(PromptTemplate).where(PromptTemplate.task_type == t.task_type).with_for_update())
        )
        before = {x.version: (x.is_active, x.ab_weight) for x in siblings}
        if active:
            t.is_active = True
            if exclusive:
                for x in siblings:
                    x.is_active = x.id == t.id
                t.ab_weight = 100
            elif weight is not None:
                t.ab_weight = weight
        else:
            if not any(x.is_active for x in siblings if x.id != t.id):
                raise Conflict("这是该任务唯一启用的版本：先启用别的版本再停用它", code="LAST_ACTIVE")
            t.is_active = False
        after = {x.version: (x.is_active, x.ab_weight) for x in siblings}
        task, version = t.task_type, t.version
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="prompt_template", object_id=prompt_id,
                 detail={"task": task, "version": version, "before": before, "after": after})  # fmt: skip


# ---- H-14：路由可改；单价表补模型 ------------------------------------------------------------


def update_route(task_type: str, values: dict[str, Any], actor: Actor) -> None:
    if (values.get("fallback_provider") is None) != (values.get("fallback_model") is None):
        raise Unprocessable("备用模型要同时给 provider 与 model，或都不给")
    ensure_model(values["provider"], values["model"])
    if values.get("fallback_provider"):
        ensure_model(values["fallback_provider"], values["fallback_model"])
    with system_session() as s, s.begin():
        row = s.scalar(select(LlmRouteConfig).where(LlmRouteConfig.task_type == task_type).with_for_update())
        if row is None:
            raise NotFound()
        keys = ("provider", "model", "fallback_provider", "fallback_model", "max_tokens", "temperature", "options")
        before = {k: getattr(row, k) for k in keys}
        for k in keys:
            setattr(row, k, values.get(k))
        row.updated_at = utcnow()
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="llm_route_config", object_id=task_type,
                 detail={"before": {k: str(v) if isinstance(v, Decimal) else v for k, v in before.items()},
                         "after": {k: str(v) if isinstance(v, Decimal) else v for k, v in values.items()}})  # fmt: skip


def model_prices() -> dict[str, dict[str, str]]:
    return dict((settings_store.get(PRICES_KEY) or {}).get("models") or {})


def upsert_model_price(key: str, input_price: Decimal, output_price: Decimal, currency: str, actor: Actor) -> None:
    """新增或改一个模型的单价（每百万 token）。只动 models 里这一项，汇率与工具单价不碰。"""
    value = settings_store.get(PRICES_KEY) or {"fx": {"CNY": "1"}, "models": {}}
    if currency not in (value.get("fx") or {}) and currency != "CNY":
        raise Unprocessable(f"汇率表里没有 {currency}")
    before = (value.get("models") or {}).get(key)
    value.setdefault("models", {})[key] = {"input": str(input_price), "output": str(output_price), "currency": currency}
    settings_store.put(PRICES_KEY, value)
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="llm_prices", object_id=key,
                 detail={"before": before, "after": value["models"][key]})  # fmt: skip


def export_prompts(out_dir: Path, *, task_type: str | None = None, version: str | None = None) -> list[Path]:
    """把在线编辑出的版本导回版本库：只写还没有文件的 {version}/{task}.md，不覆盖已有文件。
    绑定的模型与说明只在数据库（与审计日志）里，文件是 prompt 本身。导回后要同步《Prompt 设计规范》再提交。"""
    with system_session() as s:
        q = select(PromptTemplate.task_type, PromptTemplate.version, PromptTemplate.content)
        if task_type:
            q = q.where(PromptTemplate.task_type == task_type)
        if version:
            q = q.where(PromptTemplate.version == version)
        rows = s.execute(q.order_by(PromptTemplate.task_type, PromptTemplate.version)).all()
    written = []
    for task, ver, content in rows:
        path = out_dir / ver / f"{task}.md"
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if content.endswith("\n") else content + "\n", encoding="utf-8")
        written.append(path)
    return written
