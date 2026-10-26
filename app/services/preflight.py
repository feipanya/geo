"""上线前自检（M7 第 2 批，《运维手册》§6）：`python -m app.cli preflight`，上线前与每次部署后跑。

逐项给出 通过 / 提醒 / 失败 / 跳过，失败的写明怎么修；有失败时命令返回非零（部署脚本据此停下）。
生产专属的项（`.env` 权限、https、告警渠道、心跳地址等）只在 ENV=production 时查，开发环境显示「跳过」。

**不打印任何密钥**：只说「已配置 / 未配置」与非敏感的名字（OpenAI 兼容的配置名、bucket 名）；
每一行输出前再按全部密钥值替换成 ***（redact），异常信息里带出来的也挡住。
"""

import contextlib
import logging
import shutil
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import httpx
import redis
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

from app.config import PROJECT_ROOT, Env, Settings
from app.core import heartbeat
from app.core.schedule import SCHEDULE
from app.core.storage import ObjectStorage, get_storage
from app.core.timeutil import utcnow
from app.db.models import AppUser, PromptTemplate, UserWorkspaceRole
from app.db.session import system_session
from app.llm import prompts
from app.providers import is_ready
from app.services import delivery, maintenance
from app.services.permissions import Role
from app.services.reports import TRACE_WORDS  # 发件人显示名会出现在客户收件箱里，与复盘报告同一份词表

Status = Literal["ok", "warn", "fail", "skip"]
MARK: dict[Status, str] = {"ok": "✓", "warn": "!", "fail": "✗", "skip": "－"}
PLACEHOLDER = "换成"  # .env.example 里连接串的占位写法
DISK_WARN, DISK_FAIL = 70, 90  # 已用百分比：余量 < 30% 提醒（《运维手册》§6），< 10% 失败
TMP_MIN_GB = 5  # 含截图的客户数据导出包可能上 GB，打包在临时目录里做
PROBE_PREFIX = "preflight/"
BEIJING = timedelta(hours=8)


@dataclass
class Item:
    group: str
    title: str
    status: Status
    detail: str = ""


@dataclass
class Context:
    settings: Settings
    env_file: Path = PROJECT_ROOT / ".env"
    env_value: Callable[[str], str | None] = heartbeat.env_value
    storage: ObjectStorage | None = None  # None = 按配置取
    web_dist: Path = PROJECT_ROOT / "web" / "dist"
    worker_ping: Callable[[], list[dict]] | None = None  # None = 用 Celery 广播 ping
    skipped: set[str] = field(default_factory=set)  # 前面失败导致后面无法检查的组

    @property
    def production(self) -> bool:
        return self.settings.env is Env.PRODUCTION


def _short(exc: BaseException) -> str:
    orig = getattr(exc, "orig", None)  # SQLAlchemy 包着的驱动异常更好读
    msg = str(orig or exc).strip().splitlines()[0] if str(orig or exc).strip() else ""
    return f"{type(orig or exc).__name__}：{msg[:200]}" if msg else type(orig or exc).__name__


def _prod_only(ctx: Context, group: str, title: str) -> Item | None:
    return None if ctx.production else Item(group, title, "skip", "开发环境不查")


# ---- 配置 ---------------------------------------------------------------------------------------


def config_items(ctx: Context) -> list[Item]:
    s, g = ctx.settings, "配置"
    out = [Item(g, "运行环境", "ok", f"ENV={s.env.value}" + ("" if ctx.production else "（生产专属的检查跳过）"))]

    out.append(_prod_only(ctx, g, ".env 权限") or _env_file(ctx))

    urls = {
        "DATABASE_URL": s.database_url.get_secret_value(),
        "MIGRATION_DATABASE_URL": s.migration_database_url.get_secret_value(),
        "REDIS_URL": s.redis_url,
    }
    left = [k for k, v in urls.items() if PLACEHOLDER in v]
    out.append(Item(g, "连接串", "fail", f"{'、'.join(left)} 还是 .env.example 的占位值：换成真实密码") if left
               else Item(g, "连接串", "ok", "没有占位值"))  # fmt: skip

    out.append(_prod_only(ctx, g, "COOKIE_SECURE") or (
        Item(g, "COOKIE_SECURE", "ok", "true") if s.cookie_secure
        else Item(g, "COOKIE_SECURE", "fail", "false：登录 Cookie 会经明文 http 发送，生产必须是 true")
    ))  # fmt: skip

    out.append(_prod_only(ctx, g, "PUBLIC_BASE_URL") or _public_base_url(s))
    out.append(_prod_only(ctx, g, "检测数据源") or _provider(s))
    if ctx.production and s.public_base_url and s.callback_secret is None:
        out.append(Item(g, "回调密钥", "warn", "没配 CALLBACK_SECRET：不传回调地址，只靠轮询（轮询本来就是主路径）"))
    out.append(_llm(ctx))
    out += _alert_channels(ctx)
    out.append(_prod_only(ctx, g, "Sentry") or (
        Item(g, "Sentry", "ok", "已配置") if s.sentry_dsn
        else Item(g, "Sentry", "warn", "未配置：出错时只有日志，没有聚合与通知")
    ))  # fmt: skip
    out.append(_prod_only(ctx, g, "备份配置") or _backup(ctx))
    return out


def _env_file(ctx: Context) -> Item:
    g = "配置"
    if not ctx.env_file.is_file():
        return Item(g, ".env 权限", "fail", f"{ctx.env_file} 不存在：计划任务读不到心跳地址与备份配置")
    mode = stat.S_IMODE(ctx.env_file.stat().st_mode)
    if mode & 0o077:
        return Item(g, ".env 权限", "fail", f"权限是 {mode:o}：同机其他用户能读到密钥，chmod 600 .env")
    return Item(g, ".env 权限", "ok", f"{mode:o}")


def _public_base_url(s: Settings) -> Item:
    g, t = "配置", "PUBLIC_BASE_URL"
    if not s.public_base_url:
        return Item(g, t, "fail", "未配置：推送里的客户登录链接、供应商回调地址都要用它")
    if not s.public_base_url.startswith("https://"):
        return Item(g, t, "fail", f"{s.public_base_url} 不是 https：客户登录链接与回调会走明文")
    return Item(g, t, "ok", s.public_base_url)


def _provider(s: Settings) -> Item:
    g, t = "配置", "检测数据源"
    if s.effective_provider == "mock":
        return Item(g, t, "fail", "GEO_PROVIDER=mock：生产用 Mock 检测会把假数据写进业务表")
    if not is_ready(s.effective_provider):
        waiting = "、".join(job.title for job in SCHEDULE if job.provider)
        return Item(g, t, "warn", f"模力指数适配器尚未实现（B-02）：{waiting}会失败，先不加；接入后这条自动消失")
    return Item(g, t, "ok", s.effective_provider)


def _llm(ctx: Context) -> Item:
    s, g, t = ctx.settings, "配置", "大模型"
    if s.effective_llm_backend == "mock":
        return Item(g, t, "ok", "Mock（开发环境）")
    names = (["Claude"] if s.anthropic_api_key else []) + sorted(s.llm_openai_compat)
    if not names:
        return Item(g, t, "fail" if ctx.production else "warn", "没有任何大模型密钥：归因、建议、文章生成都调不通")
    return Item(g, t, "ok", f"已配置：{'、'.join(names)}（部署后跑 llm-smoke 冒烟）")


def _alert_channels(ctx: Context) -> list[Item]:
    s, g = ctx.settings, "配置"
    out = []
    smtp_ok = bool(s.smtp_host and s.smtp_from)
    if (s.alert_email_to or s.smtp_host) and not smtp_ok:
        out.append(Item(g, "邮件", "fail", "SMTP_HOST 与 SMTP_FROM 要配齐，否则告警与报告推送的邮件发不出去"))
    channels = [name for name, on in (("企业微信", s.alert_wecom_webhook), ("飞书", s.alert_feishu_webhook),
                                      ("邮件", s.alert_email_to and smtp_ok)) if on]  # fmt: skip
    if channels:
        out.append(Item(g, "告警渠道", "ok", f"{'、'.join(channels)}（配好后跑 alert-test）"))
    elif ctx.production:
        out.append(Item(g, "告警渠道", "fail", "一个告警渠道都没有：出了问题没人知道（企业微信、飞书、邮件至少一个）"))
    else:
        out.append(Item(g, "告警渠道", "skip", "开发环境不查"))
    if s.smtp_from:
        display = s.smtp_from.split("<", 1)[0] if "<" in s.smtp_from else ""
        hits = "、".join(w for w in TRACE_WORDS if w.lower() in display.lower())
        out.append(
            Item(g, "发件人显示名", "warn", f"显示名里有「{hits}」：会出现在客户收件箱里，改成交付品牌或中性名称")
            if hits else Item(g, "发件人显示名", "ok", display.strip() or "（未设显示名）")
        )  # fmt: skip
    return out


def _backup(ctx: Context) -> Item:
    g, t = "配置", "备份配置"
    recipient, bucket = ctx.env_value("BACKUP_AGE_RECIPIENT"), ctx.env_value("BACKUP_OSS_BUCKET")
    problems = []
    if not (recipient or "").startswith("age1"):
        problems.append("BACKUP_AGE_RECIPIENT 不是 age 公钥（age1 开头）")
    if not bucket:
        problems.append("BACKUP_OSS_BUCKET 未配置")
    if problems:
        return Item(g, t, "fail", "；".join(problems) + "：备份脚本会直接退出（《部署与运维方案》§11）")
    return Item(g, t, "ok", f"公钥已配置，备份 bucket {bucket}")


# ---- 计划任务心跳 -----------------------------------------------------------------------------


def heartbeat_items(ctx: Context) -> list[Item]:
    ready = is_ready(ctx.settings.effective_provider)
    jobs = [job for job in SCHEDULE if ready or not job.provider]  # 适配器没实现时，依赖它的任务还不加，心跳也后配
    g, t = "计划任务心跳", f"{len(jobs)} 个计划任务的心跳地址"
    urls = {job.heartbeat_env: ctx.env_value(job.heartbeat_env) for job in jobs}
    missing = [k for k, v in urls.items() if not v]
    bad = [k for k, v in urls.items() if v and not v.startswith(("https://", "http://"))]
    if not ctx.production:
        return [Item(g, t, "skip", f"开发环境不查（已配置 {len(urls) - len(missing)} 个）")]
    if missing or bad:
        parts = ([f"没配 {len(missing)} 个：{'、'.join(missing)}"] if missing else []) + (
            [f"不是 http(s) 地址：{'、'.join(bad)}"] if bad else []
        )
        return [Item(g, t, "fail", "；".join(parts) + "——没配心跳的任务停了没人知道（《部署与运维方案》§13.1）")]
    later = "" if ready else f"；依赖检测数据源的 {len(SCHEDULE) - len(jobs)} 个 B-02 接入后再配"
    return [Item(g, t, "ok", "全部已配置" + later)]


# ---- 数据库 -------------------------------------------------------------------------------------


def _engine(url: str) -> Engine:
    return create_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 5})


# 迁移 001、017 给应用角色设的参数（角色是集群级对象，pg_dump 不带，逻辑恢复后要手动补）
ROLE_SETTINGS = {"idle_in_transaction_session_timeout=60s", "plan_cache_mode=force_custom_plan"}


def database_items(ctx: Context) -> list[Item]:
    s, g = ctx.settings, "数据库"
    engine = _engine(s.database_url.get_secret_value())
    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT current_user AS who, current_setting('server_version') AS version, "
                "current_setting('TimeZone') AS tz, r.rolsuper AS super, r.rolbypassrls AS bypass, "
                "r.rolconfig AS config "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )).one()  # fmt: skip
    except Exception as exc:  # noqa: BLE001  连不上时后面的检查都跳过，不中断自检
        ctx.skipped.add(g)
        return [Item(g, "应用角色连接", "fail", f"连不上（DATABASE_URL）：{_short(exc)}")]
    finally:
        engine.dispose()
    out = [Item(g, "应用角色连接", "ok", f"{row.who} @ PostgreSQL {row.version.split()[0]}")]
    out.append(
        Item(g, "应用角色权限", "fail", f"{row.who} 是超级用户或有 BYPASSRLS：RLS 对它不生效，客户数据不再隔离")
        if row.super or row.bypass else Item(g, "应用角色权限", "ok", "不是超级用户、没有 BYPASSRLS")
    )  # fmt: skip
    lost = sorted(ROLE_SETTINGS - set(row.config or []))
    out.append(Item(g, "应用角色设置", "ok", "空闲事务 60 秒断开、总按实际参数规划") if not lost else
               Item(g, "应用角色设置", "fail", f"缺 {'、'.join(lost)}：逻辑恢复（pg_restore）不带角色设置，"
                                             "按《运维手册》§5.2 补 ALTER ROLE"))  # fmt: skip
    tz_fix = f"{row.tz}：建分区与 SQL 里的日期换算按数据库时区，要 Asia/Shanghai（compose 的 timezone）"
    out.append(Item(g, "数据库时区", "ok", row.tz) if row.tz == "Asia/Shanghai" else
               Item(g, "数据库时区", "fail" if ctx.production else "warn", tz_fix))  # fmt: skip
    out += _migration_role(s)
    out.append(_partitions())
    out.append(_prompts())
    return out


def _revision(current: list[str]) -> Item:
    g, t = "数据库", "迁移版本"
    logging.getLogger("alembic").setLevel(logging.WARNING)  # alembic 导入时打印的插件日志不进自检输出
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    heads = set(ScriptDirectory.from_config(cfg).get_heads())
    if set(current) != heads:
        have = "、".join(current) or "没有迁移记录"
        return Item(g, t, "fail", f"库里是 {have}，代码是 {'、'.join(sorted(heads))}：备份后 alembic upgrade head")
    return Item(g, t, "ok", f"{'、'.join(sorted(heads))}（head）")


def _migration_role(s: Settings) -> list[Item]:
    """迁移版本只有迁移角色读得到（geo_app 对 alembic_version 没有权限）；权限自检也用它跑。"""
    g, t = "数据库", "迁移角色与权限自检"
    sql = (PROJECT_ROOT / "scripts" / "check_privileges.sql").read_text(encoding="utf-8")
    queries = [q for q in sql.split(";") if "SELECT" in q]
    engine = _engine(s.migration_database_url.get_secret_value())
    try:
        with engine.connect() as conn:
            revision = list(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
            r = [conn.execute(text(q)).all() for q in queries]
    except Exception as exc:  # noqa: BLE001
        return [Item(g, t, "fail", f"迁移角色连不上（MIGRATION_DATABASE_URL，迁移与建分区要用）：{_short(exc)}")]
    finally:
        engine.dispose()
    return [_revision(revision), _privilege_result(r)]


def _privilege_result(r: list[list]) -> Item:
    g, t = "数据库", "迁移角色与权限自检"
    problems = []
    if r[0]:
        problems.append(f"geo_app 缺少访问权限：{'、'.join(x[0] for x in r[0])}")
    if r[1]:
        problems.append(f"子分区对 geo_app 有权限（直查会绕过 RLS）：{'、'.join(x[0] for x in r[1][:5])}")
    if r[2] != [(False, False)]:
        problems.append("geo_app 能改或删审计日志")
    if r[3]:
        problems.append(f"外键没带 workspace_id：{'、'.join(str(x[0]) for x in r[3])}")
    if problems:
        return Item(g, t, "fail", "；".join(problems) + "（《数据库设计》§5.1）")
    return Item(g, t, "ok", "迁移角色能连；四条自检全部通过")


def _partitions() -> Item:
    g, t = "数据库", "分区"
    statuses = maintenance.partitions()
    bad = [f"{p.table}：{p.detail}" for p in statuses if p.level == "error"]
    if bad:
        return Item(g, t, "fail", "；".join(bad) + "（python -m app.cli create-partitions）")
    warn = [p.table for p in statuses if p.level == "warn"]
    if warn:
        return Item(g, t, "warn", f"{'、'.join(warn)} 只建到下个月：检查每月 25 日的 create-partitions")
    latest = min(p.latest for p in statuses if p.latest)
    return Item(g, t, "ok", f"{len(statuses)} 张分区表都已建到 {latest:%Y-%m} 以后")


def _prompts() -> Item:
    g, t = "数据库", "prompt 基线"
    expected = {(p.task_type, p.version) for p in (prompts.parse(f.read_text(encoding="utf-8"))
                                                    for f in prompts.baseline_files())}  # fmt: skip
    with system_session() as s:
        rows = s.execute(select(PromptTemplate.task_type, PromptTemplate.version, PromptTemplate.is_active)).all()
    missing = sorted(f"{a}/{b}" for a, b in expected - {(r.task_type, r.version) for r in rows})
    no_active = sorted({a for a, _ in expected} - {r.task_type for r in rows if r.is_active})
    if missing or no_active:
        parts = ([f"没导入 {'、'.join(missing)}"] if missing else []) + (
            [f"没有启用版本：{'、'.join(no_active)}"] if no_active else []
        )
        return Item(g, t, "fail", "；".join(parts) + "（python -m app.cli sync-prompts）")
    return Item(g, t, "ok", f"{len(expected)} 份都已导入")


# ---- Redis 与 Worker --------------------------------------------------------------------------


def redis_items(ctx: Context) -> list[Item]:
    s, g = ctx.settings, "Redis 与 Worker"
    client = redis.Redis.from_url(s.redis_url, socket_timeout=3, socket_connect_timeout=3)
    try:
        client.ping()
    except redis.RedisError as exc:
        return [Item(g, "Redis 连接", "fail", f"连不上（REDIS_URL）：{_short(exc)}——Worker 收不到任务")]
    out = [Item(g, "Redis 连接", "ok", "能连")]
    if ctx.production:
        no_password = "连接串没带密码：Redis 要设 requirepass（《部署与运维方案》§7）"
        out.append(Item(g, "Redis 密码", "ok", "连接串带密码") if urlsplit(s.redis_url).password else
                   Item(g, "Redis 密码", "fail", no_password))  # fmt: skip
    try:  # 读 INFO 而不是 CONFIG GET：生产按《部署与运维方案》§7 禁用了 CONFIG 命令
        policy = client.info("memory").get("maxmemory_policy")
    except redis.RedisError as exc:
        out.append(Item(g, "淘汰策略", "fail", f"读不到（INFO memory）：{_short(exc)}"))
    else:
        out.append(Item(g, "淘汰策略", "ok", policy) if policy == "noeviction" else
                   Item(g, "淘汰策略", "fail", f"{policy}：内存满时队列里的任务会被丢掉，要 noeviction"))  # fmt: skip
    out.append(_worker(ctx))
    return out


def _worker(ctx: Context) -> Item:
    g, t = "Redis 与 Worker", "Worker"
    if ctx.settings.env is Env.TEST and ctx.worker_ping is None:
        return Item(g, t, "skip", "测试环境任务同步执行，没有 Worker")
    try:
        if ctx.worker_ping is not None:
            replies = ctx.worker_ping()
        else:
            from app.tasks.celery_app import celery

            replies = celery.control.ping(timeout=3) or []
    except Exception as exc:  # noqa: BLE001
        replies, error = [], _short(exc)
    else:
        error = ""
    if not replies:
        status: Status = "fail" if ctx.production else "warn"
        return Item(g, t, status, f"没有 Worker 应答{('：' + error) if error else ''}——入队的任务会堆在队列里")
    return Item(g, t, "ok", f"{len(replies)} 个在线")


# ---- 对象存储 -----------------------------------------------------------------------------------

_STORAGE_FIX = {
    "写入": "检查 OSS_ENDPOINT、OSS_REGION、bucket 名与子账号的 oss:PutObject",
    "读取": "子账号要有 oss:GetObject",
    "列举": "子账号要有 oss:ListObjects（M6 起删除客户数据、零残留扫描要用）",
    "签名链接": "核对 OSS_REGION 与签名方式（《部署与运维方案》§9）",
    "删除": "子账号要有 oss:DeleteObject（M6 起清理导出包、删除客户数据要用）",
    "删除后列举": "删除没生效：检查 bucket 是否开了版本控制或保留策略",
}


def storage_items(ctx: Context) -> list[Item]:
    s, g = ctx.settings, "对象存储"
    kind = f"OSS（bucket {s.oss_bucket}）" if s.storage_backend == "oss" else "本地目录"
    store = ctx.storage or get_storage()
    key = f"{PROBE_PREFIX}{uuid4().hex}.txt"
    body = f"preflight {utcnow().isoformat()}".encode()
    step, signed = "写入", "签名链接"
    try:
        store.put(key, body, "text/plain")
        step = "读取"
        if store.read(key) != body:
            raise ValueError("读回的内容与写入的不一致")
        step = "列举"
        if key not in list(store.list_keys(PROBE_PREFIX)):
            raise ValueError("列举结果里没有刚写入的文件")
        step = "签名链接"
        url = store.signed_url(key, 60)
        if url.startswith(("https://", "http://")):
            resp = httpx.get(url, timeout=10)
            if resp.status_code != 200 or resp.content != body:
                raise ValueError(f"按签名链接下载得到 HTTP {resp.status_code}")
        else:
            signed = "签名链接（本地存储不适用）"
        step = "删除"
        store.delete([key])
        step = "删除后列举"
        if key in list(store.list_keys(PROBE_PREFIX)):
            raise ValueError("删除后还能列举到")
    except Exception as exc:  # noqa: BLE001
        with contextlib.suppress(Exception):  # 清理探针失败不影响结论
            store.delete([key])
        return [Item(g, "写读删", "fail", f"{kind}：{step}失败——{_short(exc)}；{_STORAGE_FIX[step]}")]
    return [Item(g, "写读删", "ok", f"{kind}：写入、读取、列举、{signed}、删除都通")]


# ---- 服务器与应用 -------------------------------------------------------------------------------


def server_items(ctx: Context) -> list[Item]:
    g = "服务器与应用"
    out = []
    now = datetime.now().astimezone()
    out.append(_prod_only(ctx, g, "系统时区") or (
        Item(g, "系统时区", "ok", "北京时间") if now.utcoffset() == BEIJING
        else Item(g, "系统时区", "fail", f"{now:%Z}（UTC{now:%z}）：计划任务按服务器时间触发，要改成 Asia/Shanghai")
    ))  # fmt: skip
    usage = shutil.disk_usage(PROJECT_ROOT)
    used = round(usage.used / usage.total * 100, 1)
    status: Status = "fail" if used >= DISK_FAIL else "warn" if used >= DISK_WARN else "ok"
    out.append(Item(g, "磁盘", status, f"已用 {used}%，剩余 {usage.free / 1024**3:.1f} GB（余量要 ≥ 30%）"))
    tmp = tempfile.gettempdir()
    free = shutil.disk_usage(tmp).free / 1024**3
    out.append(Item(g, "临时目录", "ok" if free >= TMP_MIN_GB else "warn",
                    f"{tmp} 剩余 {free:.1f} GB（含截图的客户数据导出包在这里打包，要 ≥ {TMP_MIN_GB} GB）"))  # fmt: skip
    entries = [n for n in ("index.html", "client.html") if not (ctx.web_dist / n).is_file()]
    out.append(Item(g, "前端构建", "fail" if ctx.production else "warn",
                    f"{ctx.web_dist} 下缺 {'、'.join(entries)}：cd web && npm ci && npm run build") if entries
               else Item(g, "前端构建", "ok", "管理端与客户视图两个入口都在"))  # fmt: skip
    if g not in ctx.skipped:
        out += _app_data(g)
    return out


def _app_data(g: str) -> list[Item]:
    with system_session() as s:
        owners = s.scalar(
            select(func.count(func.distinct(UserWorkspaceRole.user_id)))
            .join(AppUser, AppUser.id == UserWorkspaceRole.user_id)
            .where(UserWorkspaceRole.role == Role.OWNER, AppUser.is_active, AppUser.deleted_at.is_(None))
        )  # fmt: skip
    brand = delivery.brand().get("name")
    return [
        Item(g, "owner 账号", "ok", f"{owners} 个") if owners
        else Item(g, "owner 账号", "warn", "还没有：python -m app.cli create-owner --email 你的邮箱"),
        Item(g, "交付品牌", "ok", brand) if brand
        else Item(g, "交付品牌", "warn", "还没设：开第一个客户账号之前在「交付与白标」设置（报告与推送里显示它）"),
    ]  # fmt: skip


# ---- 汇总 ---------------------------------------------------------------------------------------

GROUPS: tuple[tuple[str, Callable[[Context], list[Item]]], ...] = (
    ("配置", config_items),
    ("计划任务心跳", heartbeat_items),
    ("数据库", database_items),
    ("Redis 与 Worker", redis_items),
    ("对象存储", storage_items),
    ("服务器与应用", server_items),
)


def run(ctx: Context) -> list[Item]:
    items: list[Item] = []
    for group, check in GROUPS:
        try:
            items += check(ctx)
        except Exception as exc:  # noqa: BLE001  一组出错不影响其余各组
            items.append(Item(group, "检查本身出错", "fail", _short(exc)))
    return items


def secret_values(ctx: Context) -> list[str]:
    """输出前要挡住的值：SecretStr 字段、连接串里的密码、OpenAI 兼容的 key、心跳地址与 .env 里的其他密码。"""
    s = ctx.settings
    fields = (getattr(s, name) for name in type(s).model_fields)
    values = [v.get_secret_value() for v in fields if hasattr(v, "get_secret_value")]
    values += [ep.api_key.get_secret_value() for ep in s.llm_openai_compat.values()]
    for url in (s.database_url.get_secret_value(), s.migration_database_url.get_secret_value(), s.redis_url):
        password = urlsplit(url).password
        if password:
            values += [password, unquote(password)]
    values += [ctx.env_value(job.heartbeat_env) or "" for job in SCHEDULE]
    values.append(ctx.env_value("GEO_APP_PASSWORD") or "")
    return sorted({v for v in values if len(v) >= 6}, key=len, reverse=True)  # 太短的不替换，免得误伤普通文字


def redact(line: str, secrets: list[str]) -> str:
    for value in secrets:
        line = line.replace(value, "***")
    return line


def report(ctx: Context, items: list[Item]) -> tuple[str, int]:
    """渲染给人看的结果，返回（文本、失败项数）。每一行都过一遍 redact。"""
    secrets = secret_values(ctx)
    lines = [f"上线前自检（ENV={ctx.settings.env.value}）"]
    group = None
    for item in items:
        if item.group != group:
            group = item.group
            lines.append(f"\n{group}")
        lines.append(f"  {MARK[item.status]} {item.title}" + (f"  {item.detail}" if item.detail else ""))
    n = {k: sum(1 for i in items if i.status == k) for k in MARK}
    lines.append(f"\n共 {len(items)} 项：通过 {n['ok']}、提醒 {n['warn']}、失败 {n['fail']}、跳过 {n['skip']}")
    return "\n".join(redact(line, secrets) for line in lines), n["fail"]
