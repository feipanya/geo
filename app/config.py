"""全部配置的唯一入口（《开发执行方案》§1.4）。

`.env` 按项目根目录的绝对路径显式加载——宝塔计划任务的工作目录和环境变量都不可靠。
必需项缺失时启动即失败，并列出缺了哪些（A-14）。
"""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Env(StrEnum):
    DEV = "dev"
    TEST = "test"
    PRODUCTION = "production"


class DbPoolProfile(StrEnum):
    """连接池按进程角色取预算，见《部署与运维方案》§3.1。"""

    API = "api"  # uvicorn 每个 worker：pool_size=5, max_overflow=5
    WORKER = "worker"  # celery gevent -c 100：pool_size=20, max_overflow=0
    CLI = "cli"  # 计划任务：NullPool，用完即关


class ConfigError(RuntimeError):
    pass


class Settings(BaseSettings):
    # env_ignore_empty：.env.example 里留空的项（如 GEO_PROVIDER=）按"未配置"取默认值，而不是空字符串
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )

    env: Env = Env.DEV

    # 数据库：应用只用 geo_app；迁移与建分区用迁移角色（《数据库设计》§1）
    database_url: SecretStr
    migration_database_url: SecretStr
    db_pool_profile: DbPoolProfile = DbPoolProfile.API

    # 认证
    jwt_secret: SecretStr = Field(min_length=32)
    mfa_encryption_key: SecretStr
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 7
    cookie_secure: bool = True

    redis_url: str = "redis://127.0.0.1:6379/0"  # DB 0 = Celery broker（noeviction）
    sentry_dsn: str | None = None

    # 检测数据源：非生产默认 mock，防止本地调试误花钱；生产必须显式配置
    geo_provider: Literal["mock", "molizhishu"] | None = None
    # 对供应商的全局限流（B-14）。供应商 QPS 上限待确认，先保守
    provider_qps: float = Field(default=2.0, gt=0, le=100)
    # 回调（加速路径）：完整地址 = public_base_url + /hook/mlzs/ + callback_secret
    public_base_url: str | None = None
    callback_secret: SecretStr | None = Field(default=None, min_length=32)
    callback_secret_previous: SecretStr | None = None  # 轮换期间同时接受旧密钥

    # 告警渠道（企业微信 / 飞书机器人 webhook）
    alert_wecom_webhook: SecretStr | None = None
    alert_feishu_webhook: SecretStr | None = None

    # 截图存储：生产必须是 oss；local 只给开发用（B-17）
    storage_backend: Literal["oss", "local"] = "local"
    local_storage_dir: str = str(PROJECT_ROOT / ".storage")  # 仅开发用，已加入 .gitignore
    oss_endpoint: str | None = None  # 如 oss-cn-hangzhou.aliyuncs.com
    oss_region: str | None = None  # S3 兼容签名用的地域名，首次部署时按 OSS 文档核对
    oss_bucket: str | None = None
    oss_access_key_id: SecretStr | None = None
    oss_access_key_secret: SecretStr | None = None

    @field_validator("mfa_encryption_key")
    @classmethod
    def _valid_fernet_key(cls, v: SecretStr) -> SecretStr:
        try:
            Fernet(v.get_secret_value())
        except (ValueError, TypeError) as exc:
            raise ValueError(
                "不是合法的 Fernet 密钥，用 "
                "`python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'` 生成"
            ) from exc
        return v

    @model_validator(mode="after")
    def _production_rules(self) -> "Settings":
        if self.env is not Env.PRODUCTION:
            return self
        if self.geo_provider is None:
            raise ValueError("生产环境必须显式配置 GEO_PROVIDER")
        if self.storage_backend != "oss":
            raise ValueError("生产环境截图必须存 OSS（STORAGE_BACKEND=oss），本地不能留截图")
        missing = [n for n in ("oss_endpoint", "oss_bucket", "oss_access_key_id", "oss_access_key_secret")
                   if getattr(self, n) is None]  # fmt: skip
        if missing:
            raise ValueError("STORAGE_BACKEND=oss 缺少：" + ", ".join(m.upper() for m in missing))
        return self

    @property
    def effective_provider(self) -> str:
        return self.geo_provider or "mock"


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        problems = []
        for err in exc.errors():
            field = ".".join(str(p) for p in err["loc"]) or "(整体)"
            kind = "缺失" if err["type"] == "missing" else err["msg"]
            problems.append(f"  - {field.upper()}: {kind}")
        raise ConfigError("配置校验失败，请检查 .env：\n" + "\n".join(problems)) from exc


@lru_cache
def get_settings() -> Settings:
    return load_settings()
