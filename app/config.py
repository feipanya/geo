"""全部配置的唯一入口（《开发执行方案》§1.4）。

`.env` 按项目根目录的绝对路径显式加载——宝塔计划任务的工作目录和环境变量都不可靠。
必需项缺失时启动即失败，并列出缺了哪些（A-14）。
"""

import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def dotenv_path() -> Path | None:
    """`.env` 的位置（Settings 与心跳地址共用）。GEO_DOTENV=none 时不读：测试设它——部署前在服务器上跑越权测试时，
    项目根目录的 .env 是生产配置（告警 webhook、心跳地址、Redis），测试不能读到（M7 第 3 批）。"""
    value = os.environ.get("GEO_DOTENV")
    if value == "none":
        return None
    return Path(value) if value else PROJECT_ROOT / ".env"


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


class CompatEndpoint(BaseModel):
    """OpenAI 兼容接口（DeepSeek、通义、豆包、Kimi 等）：地址与密钥都从配置读，代码里不写死任何厂商地址。"""

    base_url: str
    api_key: SecretStr


class Settings(BaseSettings):
    # env_ignore_empty：.env.example 里留空的项（如 GEO_PROVIDER=）按"未配置"取默认值，而不是空字符串
    model_config = SettingsConfigDict(
        env_file=dotenv_path(), env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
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

    # 告警渠道（企业微信 / 飞书机器人 webhook、邮件）。推送成败按返回体判定（M5，services/alerts.py）
    alert_wecom_webhook: SecretStr | None = None
    alert_feishu_webhook: SecretStr | None = None
    alert_feishu_secret: SecretStr | None = None  # 飞书机器人开了签名校验时的密钥
    alert_email_to: str | None = None  # 逗号分隔：我们自己收告警的邮箱
    # 邮件（告警与报告推送共用，M5）：标准库 smtplib；ssl = 465 端口直连加密，starttls = 587 端口升级加密
    smtp_host: str | None = None
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    smtp_tls: Literal["ssl", "starttls"] = "ssl"

    # 大模型网关（《开发执行方案》§4.1）：非生产默认 mock，生产必须 live——Mock 的假分析绝不能写进生产业务表
    llm_backend: Literal["live", "mock"] | None = None
    anthropic_api_key: SecretStr | None = None
    # {"deepseek": {"base_url": "...", "api_key": "..."}}，路由里的 provider 名即这里的键
    llm_openai_compat: dict[str, CompatEndpoint] = Field(default_factory=dict)
    llm_timeout_seconds: float = Field(default=120, gt=0, le=600)  # 非流式：归因带思考时单次可能要一两分钟
    # 向量检索（《开发执行方案》§4.3）：EMBEDDING_PROVIDER 是 LLM_OPENAI_COMPAT 里的配置名，地址与密钥复用。
    # 不配 = 知识库检索退化为关键词匹配，功能不断；开发与 CI 的 Mock 后端总是可用
    embedding_provider: str | None = None
    embedding_model: str = "text-embedding-v3"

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
        if self.embedding_provider and self.embedding_provider not in self.llm_openai_compat:
            raise ValueError(f"EMBEDDING_PROVIDER={self.embedding_provider}，但 LLM_OPENAI_COMPAT 里没有这个配置名")
        if self.env is not Env.PRODUCTION:
            return self
        if self.geo_provider is None:
            raise ValueError("生产环境必须显式配置 GEO_PROVIDER")
        if self.llm_backend == "mock":
            raise ValueError("生产环境不能用 Mock 大模型（LLM_BACKEND=mock）：假分析会写进业务表")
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

    @property
    def effective_llm_backend(self) -> str:
        if self.env is Env.PRODUCTION:
            return "live"
        return self.llm_backend or "mock"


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
