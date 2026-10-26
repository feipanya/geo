"""上线前自检（M7 第 2 批）：开发环境跑通；生产配置下每一类坏配置都被拦住；输出里没有任何密钥。"""

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, delete, text

from app.config import Settings, get_settings
from app.core.schedule import SCHEDULE
from app.db.models import PromptTemplate
from app.db.session import system_session
from app.services import llm_admin, preflight
from tests.conftest import ADMIN_URL, TEST_DB

ROOT = Path(__file__).resolve().parents[2]

HEARTBEATS = {job.heartbeat_env: f"https://hc-ping.example.com/canary-{job.name}-0001" for job in SCHEDULE}
BACKUP = {"BACKUP_AGE_RECIPIENT": "age1qyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqs3290gq",
          "BACKUP_OSS_BUCKET": "geo-backup"}  # fmt: skip


def prod_settings(**overrides) -> Settings:
    base = get_settings()
    values = {
        "env": "production",
        "database_url": base.database_url.get_secret_value(),
        "migration_database_url": base.migration_database_url.get_secret_value(),
        "redis_url": base.redis_url,
        "jwt_secret": "jwt-canary-" + "j" * 32,
        "mfa_encryption_key": base.mfa_encryption_key.get_secret_value(),
        "cookie_secure": True,
        "public_base_url": "https://geo.example.com",
        "callback_secret": "callback-canary-" + "c" * 32,
        "geo_provider": "molizhishu",
        "anthropic_api_key": "sk-ant-canary-0003",
        "alert_wecom_webhook": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=wecom-canary-0004",
        "sentry_dsn": "https://sentry-canary-0005@sentry.example.com/1",
        "storage_backend": "oss",
        "oss_endpoint": "oss-cn-hangzhou.aliyuncs.com",
        "oss_bucket": "geo-shots",
        "oss_access_key_id": "AKID-canary-0006",
        "oss_access_key_secret": "oss-secret-canary-0007",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / ".env"
    path.write_text("ENV=production\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def ctx_for(settings: Settings, env_file: Path, **kw) -> preflight.Context:
    values = {**HEARTBEATS, **BACKUP, **kw.pop("env", {})}
    return preflight.Context(settings=settings, env_file=env_file, env_value=values.get, **kw)


def item(items: list[preflight.Item], title: str) -> preflight.Item:
    (found,) = [i for i in items if i.title == title]
    return found


# ---- 开发环境 -----------------------------------------------------------------------------------


@pytest.fixture
def prompts_synced() -> Iterator[None]:
    llm_admin.sync_prompts()
    yield
    with system_session() as s, s.begin():  # 全局表：用完清理
        s.execute(delete(PromptTemplate))


def test_dev_run_has_no_failures(prompts_synced):
    ctx = preflight.Context(settings=get_settings())
    items = preflight.run(ctx)
    assert [i for i in items if i.status == "fail"] == []
    assert {i.group for i in items} == {g for g, _ in preflight.GROUPS}
    assert item(items, "迁移版本").status == "ok"
    assert item(items, "迁移角色与权限自检").status == "ok"
    assert item(items, "写读删").status == "ok"
    assert item(items, "18 个计划任务的心跳地址").status == "skip"


def test_missing_prompt_baseline_fails():
    with system_session() as s, s.begin():
        s.execute(delete(PromptTemplate))
    found = preflight._prompts()
    assert found.status == "fail" and "sync-prompts" in found.detail


# ---- 生产配置：每一类坏配置都被拦住 -------------------------------------------------------------


def test_good_production_config_passes(env_file):
    items = preflight.config_items(ctx_for(prod_settings(), env_file))
    assert [i for i in items if i.status == "fail"] == []
    assert item(items, "检测数据源").status == "warn"  # 模力指数适配器尚未实现（B-02）
    assert item(items, "大模型").detail.startswith("已配置：Claude")


@pytest.mark.parametrize(
    ("overrides", "title", "expected"),
    [
        ({"database_url": "postgresql+psycopg://geo_app:换成强密码@127.0.0.1:5432/geo"}, "连接串", "DATABASE_URL"),
        ({"redis_url": "redis://:换成Redis密码@127.0.0.1:6379/0"}, "连接串", "REDIS_URL"),
        ({"cookie_secure": False}, "COOKIE_SECURE", "明文"),
        ({"public_base_url": None}, "PUBLIC_BASE_URL", "未配置"),
        ({"public_base_url": "http://geo.example.com"}, "PUBLIC_BASE_URL", "不是 https"),
        ({"geo_provider": "mock"}, "检测数据源", "假数据"),
        ({"anthropic_api_key": None}, "大模型", "没有任何大模型密钥"),
        ({"alert_wecom_webhook": None}, "告警渠道", "一个告警渠道都没有"),
        ({"alert_email_to": "ops@example.com"}, "邮件", "SMTP_HOST"),
    ],
)
def test_bad_production_config_fails(env_file, overrides, title, expected):
    items = preflight.config_items(ctx_for(prod_settings(**overrides), env_file))
    found = item(items, title)
    assert found.status == "fail" and expected in found.detail


def test_env_file_permissions(env_file):
    env_file.chmod(0o644)
    found = item(preflight.config_items(ctx_for(prod_settings(), env_file)), ".env 权限")
    assert found.status == "fail" and "chmod 600" in found.detail
    found = item(preflight.config_items(ctx_for(prod_settings(), env_file.parent / "missing")), ".env 权限")
    assert found.status == "fail" and "不存在" in found.detail


def test_sender_display_name_must_not_leak_system_name(env_file):
    s = prod_settings(smtp_host="smtp.example.com", smtp_from="GEO 监测 <report@example.com>", alert_email_to="a@b.cn")
    items = preflight.config_items(ctx_for(s, env_file))
    assert item(items, "发件人显示名").status == "warn" and "GEO" in item(items, "发件人显示名").detail
    assert "邮件" in item(items, "告警渠道").detail
    s = prod_settings(smtp_host="smtp.example.com", smtp_from="星河咨询 <report@geo-mail.example.com>")
    assert item(preflight.config_items(ctx_for(s, env_file)), "发件人显示名").status == "ok"  # 只看显示名


def test_backup_config_and_sentry(env_file):
    ctx = ctx_for(prod_settings(sentry_dsn=None), env_file, env={"BACKUP_AGE_RECIPIENT": "ssh-rsa AAAA"})
    items = preflight.config_items(ctx)
    assert item(items, "备份配置").status == "fail" and "age1" in item(items, "备份配置").detail
    assert item(items, "Sentry").status == "warn"


def test_provider_jobs_wait_for_adapter(env_file, monkeypatch):
    """模力指数适配器没实现时，依赖它的 7 个计划任务先不加，心跳也不要求；实现后就要求全部 18 个。"""
    env = {job.heartbeat_env: None for job in SCHEDULE if job.provider}
    (found,) = preflight.heartbeat_items(ctx_for(prod_settings(), env_file, env=env))
    assert found.status == "ok" and found.title == "11 个计划任务的心跳地址" and "B-02" in found.detail
    assert "核心层入队" in item(preflight.config_items(ctx_for(prod_settings(), env_file)), "检测数据源").detail
    monkeypatch.setattr(preflight, "is_ready", lambda name: True)
    (found,) = preflight.heartbeat_items(ctx_for(prod_settings(), env_file, env=env))
    assert found.status == "fail" and "HEARTBEAT_URL_ENQUEUE_CORE" in found.detail


def test_heartbeats_must_all_be_configured(env_file):
    ctx = ctx_for(prod_settings(), env_file)
    assert preflight.heartbeat_items(ctx)[0].status == "ok"
    ctx = ctx_for(prod_settings(), env_file, env={"HEARTBEAT_URL_POLL": None, "HEARTBEAT_URL_BACKUP": "hc-ping/abc"})
    (found,) = preflight.heartbeat_items(ctx)
    assert found.status == "fail"
    assert "HEARTBEAT_URL_POLL" in found.detail and "HEARTBEAT_URL_BACKUP" in found.detail


# ---- 数据库、Redis、Worker、存储的失败 -----------------------------------------------------------


def test_revision_behind_head_fails():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    (head,) = ScriptDirectory.from_config(cfg).get_heads()
    assert preflight._revision([head]).status == "ok"
    found = preflight._revision(["015"])
    assert found.status == "fail" and "alembic upgrade head" in found.detail


@pytest.fixture
def bypass_role() -> Iterator[str]:
    """角色是集群级对象：建一个临时的、有 BYPASSRLS 的角色，用完删掉（不动 geo_app）。"""
    admin = create_engine(ADMIN_URL.set(database=TEST_DB), isolation_level="AUTOCOMMIT")
    drop = [f"REVOKE CONNECT ON DATABASE {TEST_DB} FROM geo_preflight_bypass", "DROP ROLE geo_preflight_bypass"]
    with admin.connect() as conn:
        if conn.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = 'geo_preflight_bypass'")):
            for sql in drop:
                conn.execute(text(sql))
        conn.execute(text("CREATE ROLE geo_preflight_bypass LOGIN PASSWORD 'bypass-pass-123' BYPASSRLS"))
        conn.execute(text(f"GRANT CONNECT ON DATABASE {TEST_DB} TO geo_preflight_bypass"))
    yield ADMIN_URL.set(database=TEST_DB, username="geo_preflight_bypass", password="bypass-pass-123").render_as_string(
        False
    )
    with admin.connect() as conn:
        for sql in drop:
            conn.execute(text(sql))
    admin.dispose()


def test_app_role_with_bypassrls_fails(env_file, bypass_role):
    items = preflight.database_items(ctx_for(prod_settings(database_url=bypass_role), env_file))
    found = item(items, "应用角色权限")
    assert found.status == "fail" and "BYPASSRLS" in found.detail


def test_app_role_settings_lost_after_logical_restore_fail(env_file, bypass_role):
    """pg_dump 不带角色设置：逻辑恢复时手工重建的应用角色若漏了迁移 001、017 的设置，自检要报出来。"""
    items = preflight.database_items(ctx_for(prod_settings(), env_file))
    assert item(items, "应用角色设置").status == "ok"  # 迁移建的 geo_app 两项都有
    found = item(preflight.database_items(ctx_for(prod_settings(database_url=bypass_role), env_file)), "应用角色设置")
    assert found.status == "fail"
    assert "plan_cache_mode=force_custom_plan" in found.detail and "idle_in_transaction" in found.detail


def test_unreachable_database_and_redis_fail(env_file):
    s = prod_settings(
        database_url="postgresql+psycopg://geo_app:x@127.0.0.1:1/geo", redis_url="redis://:p@127.0.0.1:1/0"
    )
    ctx = ctx_for(s, env_file)
    (db,) = preflight.database_items(ctx)
    assert db.status == "fail" and "连不上" in db.detail
    assert "数据库" in ctx.skipped
    (r,) = preflight.redis_items(ctx)
    assert r.status == "fail" and "连不上" in r.detail


def test_redis_without_password_fails_in_production(env_file):
    found = item(
        preflight.redis_items(ctx_for(prod_settings(), env_file, worker_ping=lambda: [{"w": {}}])), "Redis 密码"
    )
    assert found.status == "fail"


def test_eviction_policy_read_without_config_command(env_file, monkeypatch):
    """生产按《部署与运维方案》§7 禁用了 CONFIG：淘汰策略照样要查到（原来只能「跳过」，noeviction 没人查）。"""
    import redis

    def disabled(*_a, **_k):
        raise redis.ResponseError("unknown command 'CONFIG'")

    monkeypatch.setattr(redis.Redis, "config_get", disabled)
    ctx = ctx_for(prod_settings(), env_file, worker_ping=lambda: [{"w": {}}])
    assert item(preflight.redis_items(ctx), "淘汰策略").status == "ok"  # 测试用的 Redis 是默认的 noeviction

    real_info = redis.Redis.info
    monkeypatch.setattr(
        redis.Redis,
        "info",
        lambda self, section=None, *a, **k: (
            {"maxmemory_policy": "allkeys-lru"} if section == "memory" else real_info(self, section, *a, **k)
        ),
    )
    found = item(preflight.redis_items(ctx), "淘汰策略")
    assert found.status == "fail" and "allkeys-lru" in found.detail


@pytest.mark.parametrize(("replies", "status"), [([], "fail"), ([{"celery@w1": {"ok": "pong"}}], "ok")])
def test_worker_ping(env_file, replies, status):
    found = preflight._worker(ctx_for(prod_settings(), env_file, worker_ping=lambda: replies))
    assert found.status == status


class FakeStorage:
    def __init__(self, fail_at: str | None = None, url: str = "file:///x") -> None:
        self.files: dict[str, bytes] = {}
        self.fail_at, self.url, self.deleted = fail_at, url, []

    def put(self, key, data, content_type):
        if self.fail_at == "put":
            raise RuntimeError("AccessDenied")
        self.files[key] = data

    def read(self, key):
        return self.files[key]

    def list_keys(self, prefix):
        return iter([] if self.fail_at == "list" else [k for k in self.files if k.startswith(prefix)])

    def signed_url(self, key, expires=60):
        return self.url

    def delete(self, keys):
        self.deleted += keys
        if self.fail_at != "delete":
            for k in keys:
                self.files.pop(k, None)
        return len(keys)


@pytest.mark.parametrize(
    ("fail_at", "step", "hint"),
    [
        ("put", "写入失败", "oss:PutObject"),
        ("list", "列举失败", "oss:ListObjects"),
        ("delete", "删除后列举失败", "保留策略"),
    ],
)
def test_storage_probe_reports_failing_step(env_file, fail_at, step, hint):
    store = FakeStorage(fail_at)
    (found,) = preflight.storage_items(ctx_for(prod_settings(), env_file, storage=store))
    assert found.status == "fail" and step in found.detail and hint in found.detail
    assert store.deleted  # 失败时也清理探针


def test_storage_probe_downloads_signed_url(env_file, monkeypatch):
    store = FakeStorage(url="https://geo-shots.oss-cn-hangzhou.aliyuncs.com/preflight/x?sig=1")
    got = {}

    def fake_get(url, timeout):
        got["url"] = url
        key = next(iter(store.files))
        return httpx.Response(200, content=store.files[key])

    monkeypatch.setattr(preflight.httpx, "get", fake_get)
    (found,) = preflight.storage_items(ctx_for(prod_settings(), env_file, storage=store))
    assert found.status == "ok" and "签名链接、删除" in found.detail and got["url"] == store.url
    assert store.files == {}
    monkeypatch.setattr(preflight.httpx, "get", lambda url, timeout: httpx.Response(403))
    (found,) = preflight.storage_items(ctx_for(prod_settings(), env_file, storage=FakeStorage(url=store.url)))
    assert found.status == "fail" and "签名链接失败" in found.detail and "OSS_REGION" in found.detail


# ---- 不打印任何密钥 ------------------------------------------------------------------------------


def test_report_never_prints_secrets(env_file, monkeypatch):
    s = prod_settings(
        redis_url="redis://:redis-canary-0008@127.0.0.1:1/0",
        llm_openai_compat={"deepseek": {"base_url": "https://api.example.com/v1", "api_key": "sk-compat-canary-0009"}},
        smtp_host="smtp.example.com", smtp_from="星河 <r@example.com>", smtp_password="smtp-canary-0010",
        alert_feishu_secret="feishu-canary-0011",
    )  # fmt: skip
    canaries = [
        s.jwt_secret.get_secret_value(), s.callback_secret.get_secret_value(), s.mfa_encryption_key.get_secret_value(),
        s.database_url.get_secret_value(), "sk-ant-canary-0003", s.alert_wecom_webhook.get_secret_value(),
        "AKID-canary-0006", "oss-secret-canary-0007", "redis-canary-0008", "sk-compat-canary-0009",
        "smtp-canary-0010", "feishu-canary-0011", *HEARTBEATS.values(),
    ]  # fmt: skip

    class LeakyStorage(FakeStorage):
        def put(self, key, data, content_type):  # 让异常信息里带出全部密钥
            raise RuntimeError("boom " + " ".join(canaries))

    ctx = ctx_for(s, env_file, storage=LeakyStorage(), worker_ping=lambda: [])
    items = [*preflight.run(ctx), preflight.Item("配置", "回显", "fail", " ".join(canaries))]
    text_out, failed = preflight.report(ctx, items)
    assert failed >= 3  # 存储、Redis 连不上、回显
    assert "redis-canary-0008" not in text_out and "boom" in text_out
    leaked = [c for c in canaries if c in text_out]
    assert leaked == []
    assert "***" in text_out


def test_cli_preflight_exit_code(monkeypatch, capsys, prompts_synced):
    from app import cli

    assert cli.main(["preflight"]) == 0  # 开发环境：没有失败项
    assert "上线前自检（ENV=test）" in capsys.readouterr().out
    monkeypatch.setattr(preflight, "run", lambda ctx: [preflight.Item("配置", "x", "fail", "坏了")])
    with pytest.raises(SystemExit) as exc:
        cli.main(["preflight"])
    assert "1 项失败" in str(exc.value)
