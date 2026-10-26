"""① 租户与账号（《数据库设计》§4 ①）。"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Integer,
    Numeric,
    SmallInteger,
    Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, created_at_column, id_column


class Workspace(Base):
    __tablename__ = "workspace"

    id: Mapped[int] = id_column()
    name: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(Text)
    industry: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="trial")
    contact_name: Mapped[str | None] = mapped_column(Text)
    contact_email: Mapped[str | None] = mapped_column(Text)  # CITEXT
    plan_name: Mapped[str | None] = mapped_column(Text)
    monthly_quota: Mapped[int | None] = mapped_column(Integer)
    service_fee: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))  # 月服务费，算「监测成本 / 服务费」
    service_start: Mapped[date | None] = mapped_column(Date)
    service_end: Mapped[date | None] = mapped_column(Date)
    quota_action: Mapped[str] = mapped_column(Text, server_default="alert")  # alert / downgrade / stop
    data_retain_days: Mapped[int] = mapped_column(Integer, server_default="90")
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    terminated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # M6：保留期从这一刻算起
    data_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # M6：数据删除完成的时间


class AppUser(Base):
    __tablename__ = "app_user"

    id: Mapped[int] = id_column()
    email: Mapped[str] = mapped_column(Text)  # 库里是 CITEXT，比较时大小写不敏感
    password_hash: Mapped[str | None] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    user_type: Mapped[str] = mapped_column(Text)  # internal / client
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, server_default="false")
    mfa_secret_enc: Mapped[str | None] = mapped_column(Text)
    failed_attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserWorkspaceRole(Base):
    """workspace_id 为 NULL 表示全局角色（owner）。"""

    __tablename__ = "user_workspace_role"

    id: Mapped[int] = id_column()
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("app_user.id"))
    workspace_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("workspace.id"))
    role: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()


class Invitation(Base):
    __tablename__ = "invitation"

    id: Mapped[int] = id_column()
    email: Mapped[str] = mapped_column(Text)
    workspace_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("workspace.id"))
    role: Mapped[str] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(Text)
    invited_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("app_user.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # 撤销即失效（M5）
    created_at: Mapped[datetime] = created_at_column()


class UserSession(Base):
    __tablename__ = "user_session"

    id: Mapped[int] = id_column()
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("app_user.id"))
    refresh_token_hash: Mapped[str] = mapped_column(Text)
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()


class MfaRecoveryCode(Base):
    __tablename__ = "mfa_recovery_code"

    id: Mapped[int] = id_column()
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("app_user.id"))
    code_hash: Mapped[str] = mapped_column(Text)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()


class AuditLog(Base):
    """append-only：geo_app 对父表与各月分区都没有 UPDATE / DELETE 权限。"""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    log_month: Mapped[date] = mapped_column(Date, primary_key=True)
    occurred_at: Mapped[datetime] = created_at_column()
    user_id: Mapped[int | None] = mapped_column(BigInteger)
    user_email: Mapped[str | None] = mapped_column(Text)
    workspace_id: Mapped[int | None] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(Text)
    object_type: Mapped[str | None] = mapped_column(Text)
    object_id: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(Text)


class DeliverySetting(Base):
    """客户交付设置（M5，迁移 015）：白标覆盖、报告周期、客户侧推送渠道。每个客户最多一行，没有行 = 全部默认。
    webhook 与签名密钥应用层加密后存（地址本身就是凭据），接口只返回「已配置」。"""

    __tablename__ = "delivery_setting"

    workspace_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("workspace.id"), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(Text)
    logo_oss_key: Mapped[str | None] = mapped_column(Text)
    report_cycle: Mapped[str] = mapped_column(Text, server_default="off")  # off / weekly / monthly
    wecom_webhook_enc: Mapped[str | None] = mapped_column(Text)
    feishu_webhook_enc: Mapped[str | None] = mapped_column(Text)
    feishu_secret_enc: Mapped[str | None] = mapped_column(Text)
    push_emails: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("app_user.id"))
    updated_at: Mapped[datetime] = created_at_column()


class WorkspaceExport(Base):
    """客户数据导出（M6，迁移 016，H-20）：owner 发起，后台打成 ZIP 存进对象存储，7 天内可下载。"""

    __tablename__ = "workspace_export"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("workspace.id"))
    status: Mapped[str] = mapped_column(Text, server_default="queued")  # queued/running/succeeded/failed/expired
    include_screenshots: Mapped[bool] = mapped_column(Boolean, server_default="false")
    oss_key: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    download_count: Mapped[int] = mapped_column(Integer, server_default="0")
    last_downloaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("app_user.id"))
    created_at: Mapped[datetime] = created_at_column()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
