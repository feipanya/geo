"""⑧ 系统（《数据库设计》§4 ⑧）。"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    FetchedValue,
    ForeignKey,
    Identity,
    Integer,
    Numeric,
    SmallInteger,
    Text,
    Uuid,
)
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
    push_attempts: Mapped[int] = mapped_column(SmallInteger, server_default="1")  # 重推最多到 3（M5）


class SystemSetting(Base):
    __tablename__ = "system_setting"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)
    description: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = created_at_column()


class PromptTemplate(Base):
    """Prompt 版本（《开发执行方案》§4.4）：运行时只读这里；app/prompts/ 的文件是基线，sync-prompts 导入。"""

    __tablename__ = "prompt_template"

    id: Mapped[int] = id_column()
    task_type: Mapped[str] = mapped_column(Text)
    version: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="false")
    ab_weight: Mapped[int] = mapped_column(Integer, server_default="100")
    # H-15：版本可绑定模型做 A/B（两者同时有或同时没有）；note 记这一版改了什么
    provider: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = created_at_column()


class LlmRouteConfig(Base):
    """任务 → 模型路由（H-14）：改模型只改配置。"""

    __tablename__ = "llm_route_config"

    id: Mapped[int] = id_column()
    task_type: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    fallback_provider: Mapped[str | None] = mapped_column(Text)
    fallback_model: Mapped[str | None] = mapped_column(Text)
    max_tokens: Mapped[int | None] = mapped_column(Integer)
    temperature: Mapped[Decimal | None] = mapped_column(Numeric(3, 2))
    options: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = created_at_column()


class LlmCallLog(Base):
    """每次大模型调用一行（含失败与不合格的尝试），按 run_date 分区。成本另写 cost_record（source='llm'）。"""

    __tablename__ = "llm_call_log"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    run_date: Mapped[date] = mapped_column(Date, primary_key=True)
    workspace_id: Mapped[int | None] = mapped_column(BigInteger)
    task_type: Mapped[str] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str | None] = mapped_column(Text)  # ok / invalid / refused / error
    error: Mapped[str | None] = mapped_column(Text)
    ref_type: Mapped[str | None] = mapped_column(Text)
    ref_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = created_at_column()


class BackupRecord(Base):
    """备份与恢复演练记录（H-17）：backup.sh 跑完写一条，恢复演练由 owner 在管理端登记。系统级表。"""

    __tablename__ = "backup_record"

    id: Mapped[int] = id_column()
    kind: Mapped[str] = mapped_column(Text)  # backup / restore_drill
    status: Mapped[str] = mapped_column(Text)  # succeeded / failed
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = created_at_column()
    file_name: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = created_at_column()
