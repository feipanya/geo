"""⑧ 系统（《数据库设计》§4 ⑧）。"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, FetchedValue, ForeignKey, Integer, Numeric, Text, Uuid
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, created_at_column, id_column


class AsyncJob(Base):
    __tablename__ = "async_job"

    id: Mapped[int] = id_column()
    public_id: Mapped[uuid.UUID] = mapped_column(Uuid, server_default=FetchedValue())  # 库里 gen_random_uuid()
    workspace_id: Mapped[int | None] = mapped_column(BigInteger)
    job_type: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="queued")
    progress: Mapped[Decimal] = mapped_column(Numeric(4, 3), server_default="0")
    params: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    celery_task_id: Mapped[str | None] = mapped_column(Text)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("app_user.id"))
    created_at: Mapped[datetime] = created_at_column()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AlertRule(Base):
    __tablename__ = "alert_rule"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int | None] = mapped_column(BigInteger)  # NULL = 全局规则
    rule_type: Mapped[str] = mapped_column(Text)
    threshold: Mapped[dict[str, Any]] = mapped_column(JSONB)
    channels: Mapped[list[str]] = mapped_column(ARRAY(Text))
    recipients: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    silence_minutes: Mapped[int] = mapped_column(Integer, server_default="60")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    updated_at: Mapped[datetime] = created_at_column()


class AlertLog(Base):
    __tablename__ = "alert_log"

    id: Mapped[int] = id_column()
    rule_id: Mapped[int | None] = mapped_column(BigInteger)
    workspace_id: Mapped[int | None] = mapped_column(BigInteger)
    level: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    message: Mapped[str | None] = mapped_column(Text)
    triggered_at: Mapped[datetime] = created_at_column()
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    channel_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class SystemSetting(Base):
    __tablename__ = "system_setting"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)
    description: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = created_at_column()
