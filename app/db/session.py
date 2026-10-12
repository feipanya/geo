"""数据库会话与租户上下文（《开发执行方案》§1.3）。

- 每个事务开头用 set_config(..., true) 注入 app.workspace_id / app.is_owner，供 RLS 判定。
  不拼 SET LOCAL 字符串：SET 不能带绑定参数，拼接即注入点
- 没有租户上下文的 session 一律报错，宁可失败也不裸跑
- 跨租户的后台流程显式使用 system_session()；app/api/ 下禁止出现（CI 检查）
"""

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import DbPoolProfile, get_settings


@dataclass(frozen=True)
class TenantContext:
    workspace_id: int | None
    is_owner: bool


SYSTEM_CONTEXT = TenantContext(workspace_id=None, is_owner=True)

# 连接预算见《部署与运维方案》§3.1
_POOL_KWARGS: dict[DbPoolProfile, dict[str, Any]] = {
    DbPoolProfile.API: {"pool_size": 5, "max_overflow": 5, "pool_timeout": 10},
    DbPoolProfile.WORKER: {"pool_size": 20, "max_overflow": 0, "pool_timeout": 10},
    DbPoolProfile.CLI: {"poolclass": NullPool},
}


def _json_default(value: Any) -> Any:
    """供应商响应用 Decimal 解析以保证金额精确；写入 JSONB 时转回数字，日期转 ISO 字符串。"""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, date | datetime):
        return value.isoformat()
    raise TypeError(f"无法序列化为 JSON：{type(value).__name__}")


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=_json_default)


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        json_serializer=json_dumps,
        **_POOL_KWARGS[settings.db_pool_profile],
    )


@event.listens_for(Session, "after_begin")
def _inject_tenant(session: Session, _transaction: Any, connection: Any) -> None:
    ctx: TenantContext | None = session.info.get("tenant")
    if ctx is None:
        raise RuntimeError("session 没有租户上下文：请用 tenant_session() 或 system_session() 创建")
    connection.execute(
        text("SELECT set_config('app.workspace_id', :ws, true), set_config('app.is_owner', :owner, true)"),
        {"ws": "" if ctx.workspace_id is None else str(ctx.workspace_id), "owner": "on" if ctx.is_owner else "off"},
    )


def tenant_session(ctx: TenantContext) -> Session:
    return Session(bind=get_engine(), info={"tenant": ctx}, expire_on_commit=False)


def workspace_session(workspace_id: int) -> Session:
    """只能看到这一个 workspace 的数据（owner 访问单个客户时也用它，最小权限）。"""
    return tenant_session(TenantContext(workspace_id=workspace_id, is_owner=False))


def system_session() -> Session:
    """跨租户的后台流程专用：认证、轮询、对账、跨客户汇总。"""
    return tenant_session(SYSTEM_CONTEXT)
