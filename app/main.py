"""FastAPI 入口。生产启动：

    uvicorn app.main:app --workers 2 --no-access-log --proxy-headers --forwarded-allow-ips 127.0.0.1

--no-access-log：回调路径里含密钥，访问日志一律由应用自己的结构化日志记（《部署与运维方案》§10）。
"""

from fastapi import Depends, FastAPI
from sqlalchemy import text

from app.api import hook
from app.api.admin import (
    articles,
    brands,
    insights,
    kb,
    knowledge,
    lexicon,
    market,
    monitor,
    monitoring,
    operation,
    overview,
    publishing,
    questions,
    reports,
    tasks,
    tracking,
)
from app.api.auth import routes as auth_routes
from app.api.client import monitor as client_monitor
from app.api.client import reports as client_reports
from app.api.deps import require_internal
from app.api.system import audit as system_audit
from app.api.system import data as system_data
from app.api.system import delivery as system_delivery
from app.api.system import llm as system_llm
from app.api.system import maintenance as system_maintenance
from app.api.system import ops as system_ops
from app.api.system import platform as system_platform
from app.api.system import routes as system_routes
from app.config import get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging
from app.core.sentry import init_sentry
from app.db.session import get_engine


def create_app() -> FastAPI:
    settings = get_settings()  # 配置缺失在这里直接失败并列出缺项（A-14）
    configure_logging("api")
    init_sentry(settings.sentry_dsn, environment=settings.env, component="api")

    app = FastAPI(
        title="GEO 系统",
        version="0.1.0",
        docs_url=None if settings.env == "production" else "/api/docs",
        openapi_url=None if settings.env == "production" else "/api/openapi.json",
    )
    install_error_handlers(app)
    for module in (
        auth_routes, system_routes, system_ops, system_platform, system_llm, system_maintenance, system_delivery,
        system_audit, system_data,
        client_monitor, client_reports, hook,
    ):  # fmt: skip
        app.include_router(module.router)
    # /api/admin 只给内部账号：客户账号一律 403，先于各端点自己的依赖（M5 第 1 批，tests/security/test_idor.py）
    internal_only = [Depends(require_internal)]
    for router in (
        overview.router, brands.router, knowledge.router, kb.router, lexicon.router, articles.router,
        publishing.router, questions.router, monitor.router, monitoring.router, insights.router, market.router,
        operation.router, tasks.router, tracking.router, reports.router, monitor.run_router, operation.ws_router,
    ):  # fmt: skip
        app.include_router(router, dependencies=internal_only)

    @app.get("/api/health", tags=["ops"])
    def health() -> dict[str, str]:
        """给境内外部 Uptime 监控用（《部署与运维方案》§13）。不读任何业务表。"""
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok"}

    return app


app = create_app()
