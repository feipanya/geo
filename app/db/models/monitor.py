"""④ 监测 / ⑤ 成本（《数据库设计》§4 ④⑤）。分区表的主键含分区键 run_date。"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Identity, Integer, Numeric, SmallInteger, Text
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, created_at_column, id_column


def _partitioned_id() -> Mapped[int]:
    return mapped_column(BigInteger, Identity(always=True), primary_key=True)


def _run_date_pk() -> Mapped[date]:
    return mapped_column(Date, primary_key=True)


class PlatformDict(Base):
    __tablename__ = "platform_dict"

    code: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    is_mobile: Mapped[bool] = mapped_column(Boolean)
    supports_reasoning: Mapped[bool] = mapped_column(Boolean)
    is_enabled: Mapped[bool] = mapped_column(Boolean)
    sort_order: Mapped[int] = mapped_column(Integer)


class PriceTable(Base):
    __tablename__ = "price_table"

    id: Mapped[int] = id_column()
    provider: Mapped[str] = mapped_column(Text)
    platform_code: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(Text)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    measured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sample_count: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = created_at_column()


class MonitorConfig(Base):
    __tablename__ = "monitor_config"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    tier: Mapped[str] = mapped_column(Text)
    platform_codes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    mode: Mapped[str] = mapped_column(Text)
    screenshot: Mapped[int] = mapped_column(SmallInteger, server_default="1")
    dual_device: Mapped[bool] = mapped_column(Boolean, server_default="false")
    frequency_type: Mapped[str] = mapped_column(Text)
    frequency_detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    updated_at: Mapped[datetime] = created_at_column()


class ProviderTask(Base):
    __tablename__ = "provider_task"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    provider: Mapped[str] = mapped_column(Text)
    consumer_task_id: Mapped[str] = mapped_column(Text)
    provider_task_id: Mapped[str | None] = mapped_column(Text)
    run_date: Mapped[date] = mapped_column(Date)
    tier: Mapped[str] = mapped_column(Text)
    batch_seq: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    question_count: Mapped[int | None] = mapped_column(Integer)
    platform_count: Mapped[int | None] = mapped_column(Integer)
    subtask_count: Mapped[int | None] = mapped_column(Integer)
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    actual_cost: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    timeout_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    callback_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_count: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()


class ProviderSubtask(Base):
    __tablename__ = "provider_subtask"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    provider_task_id: Mapped[int] = mapped_column(BigInteger)
    provider_subtask_id: Mapped[str | None] = mapped_column(Text)
    question_id: Mapped[int] = mapped_column(BigInteger)
    platform_code: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)


class RawAnswer(Base):
    __tablename__ = "raw_answer"

    id: Mapped[int] = _partitioned_id()
    run_date: Mapped[date] = _run_date_pk()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    question_id: Mapped[int] = mapped_column(BigInteger)
    provider_subtask_id: Mapped[int | None] = mapped_column(BigInteger)
    provider: Mapped[str] = mapped_column(Text)
    provider_version: Mapped[str | None] = mapped_column(Text)
    platform_code: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(Text)
    region_code: Mapped[str | None] = mapped_column(Text)
    answer_text: Mapped[str | None] = mapped_column(Text)
    reasoning_text: Mapped[str | None] = mapped_column(Text)
    search_keywords: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    recommended_questions: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    mention_position: Mapped[int | None] = mapped_column(Integer)
    mention_context: Mapped[str | None] = mapped_column(Text)
    sentiment: Mapped[str | None] = mapped_column(Text)
    category_ranking: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    screenshot_oss_key: Mapped[str | None] = mapped_column(Text)
    share_url: Mapped[str | None] = mapped_column(Text)
    probe_ip: Mapped[str | None] = mapped_column(INET)
    cost: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB)
    llm_filled: Mapped[list[str] | None] = mapped_column(
        ARRAY(Text)
    )  # B-04：本地模型补算的字段，None = 全部来自 Provider
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()


class AnswerReference(Base):
    __tablename__ = "answer_reference"

    id: Mapped[int] = _partitioned_id()
    run_date: Mapped[date] = _run_date_pk()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    answer_id: Mapped[int] = mapped_column(BigInteger)
    ref_index: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    url_normalized: Mapped[str] = mapped_column(Text)
    domain: Mapped[str] = mapped_column(Text)
    site: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    publish_time: Mapped[date | None] = mapped_column(Date)
    icon: Mapped[str | None] = mapped_column(Text)
    is_cited: Mapped[bool] = mapped_column(Boolean, server_default="false")
    owner_type: Mapped[str | None] = mapped_column(Text)
    matched_article_id: Mapped[int | None] = mapped_column(BigInteger)


class AnswerBrandRanking(Base):
    __tablename__ = "answer_brand_ranking"

    id: Mapped[int] = _partitioned_id()
    run_date: Mapped[date] = _run_date_pk()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    answer_id: Mapped[int] = mapped_column(BigInteger)
    brand_name: Mapped[str] = mapped_column(Text)
    rank: Mapped[int | None] = mapped_column(Integer)
    is_own: Mapped[bool] = mapped_column(Boolean, server_default="false")
    is_known_competitor: Mapped[bool] = mapped_column(Boolean, server_default="false")


class AnswerKeywordEval(Base):
    __tablename__ = "answer_keyword_eval"

    id: Mapped[int] = _partitioned_id()
    run_date: Mapped[date] = _run_date_pk()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    answer_id: Mapped[int] = mapped_column(BigInteger)
    keyword: Mapped[str] = mapped_column(Text)
    nature: Mapped[str | None] = mapped_column(Text)
    context: Mapped[str | None] = mapped_column(Text)


class AnswerVideo(Base):
    __tablename__ = "answer_video"

    id: Mapped[int] = _partitioned_id()
    run_date: Mapped[date] = _run_date_pk()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    answer_id: Mapped[int] = mapped_column(BigInteger)
    video_platform: Mapped[str | None] = mapped_column(Text)
    video_id: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    cover: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(Text)
    duration: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int | None] = mapped_column(Integer)


class CostRecord(Base):
    __tablename__ = "cost_record"

    id: Mapped[int] = _partitioned_id()
    run_date: Mapped[date] = _run_date_pk()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(Text)
    platform_code: Mapped[str | None] = mapped_column(Text)
    mode: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    ref_type: Mapped[str | None] = mapped_column(Text)
    ref_id: Mapped[int | None] = mapped_column(BigInteger)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    input_tokens: Mapped[int | None] = mapped_column(Integer)  # 大模型调用才有
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = created_at_column()


class DailyCostSummary(Base):
    __tablename__ = "daily_cost_summary"

    workspace_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    stat_date: Mapped[date] = mapped_column(Date, primary_key=True)
    source: Mapped[str] = mapped_column(Text, primary_key=True)
    call_count: Mapped[int] = mapped_column(Integer, server_default="0")
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 4), server_default="0")
    updated_at: Mapped[datetime] = created_at_column()


class ReconciliationLog(Base):
    __tablename__ = "reconciliation_log"

    id: Mapped[int] = id_column()
    stat_date: Mapped[date] = mapped_column(Date)
    provider: Mapped[str] = mapped_column(Text)
    local_count: Mapped[int | None] = mapped_column(Integer)
    local_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    remote_count: Mapped[int | None] = mapped_column(Integer)
    remote_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    diff_rate: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    status: Mapped[str] = mapped_column(Text)
    checked_at: Mapped[datetime] = created_at_column()
