"""⑥ 分析 / ⑦ 内容（《数据库设计》§4 ⑥⑦）。M2 先映射外部文章登记、引用追踪与人工校正用到的表。"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Integer, Numeric, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, created_at_column, id_column


class Article(Base):
    __tablename__ = "article"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="draft")
    source_type: Mapped[str | None] = mapped_column(
        Text
    )  # operation_suggestion / keyword_gap / negative_keyword / manual
    source_ref: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    target_question_id: Mapped[int | None] = mapped_column(BigInteger)
    target_keywords: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    # 生成（F-05 / F-06）：prompt 版本与模型记在文章上，A/B 与打回率按它统计
    prompt_version: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    alt_titles: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    target_platform: Mapped[str | None] = mapped_column(Text)
    word_count: Mapped[int | None] = mapped_column(Integer)
    rag_refs: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    images: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    # 审核前自动检测（F-08）
    ai_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    duplicate_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    sensitive_hits: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    check_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    checked_hash: Mapped[str | None] = mapped_column(Text)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 审核（F-09 / F-10）
    reviewed_by: Mapped[int | None] = mapped_column(BigInteger)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reject_category: Mapped[str | None] = mapped_column(Text)
    reject_reason: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ArticleRevision(Base):
    """修改留痕（F-11）：每次保存一份快照与按字计的增删量；generated = 模型初稿，edit = 人工修改。"""

    __tablename__ = "article_revision"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    article_id: Mapped[int] = mapped_column(BigInteger)
    revision_no: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text, server_default="edit")
    diff: Mapped[str | None] = mapped_column(Text)
    snapshot: Mapped[str | None] = mapped_column(Text)
    chars_added: Mapped[int] = mapped_column(Integer, server_default="0")
    chars_removed: Mapped[int] = mapped_column(Integer, server_default="0")
    edited_by: Mapped[int | None] = mapped_column(BigInteger)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()


class ArticleReview(Base):
    """审核记录（F-10 / H-15）：每次通过或打回一条，打回率与打回原因分布按它统计。"""

    __tablename__ = "article_review"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    article_id: Mapped[int] = mapped_column(BigInteger)
    decision: Mapped[str] = mapped_column(Text)  # approved / rejected
    reject_category: Mapped[str | None] = mapped_column(Text)
    reject_reason: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    chars_changed: Mapped[int] = mapped_column(Integer, server_default="0")
    reviewed_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = created_at_column()


class ArticleUrl(Base):
    """进入引用追踪的已发布链接：系统内发布由 F-14 自动写入，系统外发布由 F-18 登记。"""

    __tablename__ = "article_url"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    article_id: Mapped[int | None] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    platform_type: Mapped[str | None] = mapped_column(Text)
    account_id: Mapped[int | None] = mapped_column(BigInteger)  # 系统内发布（F-14）时记发布账号
    url: Mapped[str] = mapped_column(Text)
    url_normalized: Mapped[str] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_referenced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_cited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_mention_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    link_status: Mapped[str] = mapped_column(Text, server_default="ok")
    created_at: Mapped[datetime] = created_at_column()


class PublishAccount(Base):
    """发布账号与节奏限流（F-13）。平台凭据（credential_ref）留给 P3 的平台适配器，半自动发布用不到。"""

    __tablename__ = "publish_account"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    platform_type: Mapped[str] = mapped_column(Text)
    account_name: Mapped[str] = mapped_column(Text)
    daily_limit: Mapped[int] = mapped_column(Integer, server_default="3")
    min_interval_minutes: Mapped[int] = mapped_column(Integer, server_default="120")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime] = created_at_column()


class PublishPlan(Base):
    """发布排期（F-12）。半自动：到点提醒，人工发到平台后回填链接即完成发布（F-14 / F-15）。"""

    __tablename__ = "publish_plan"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    article_id: Mapped[int] = mapped_column(BigInteger)
    account_id: Mapped[int] = mapped_column(BigInteger)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, server_default="scheduled")
    mode: Mapped[str] = mapped_column(Text, server_default="manual")
    published_url: Mapped[str | None] = mapped_column(Text)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # 实际发布时间
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # 最近一次到期提醒
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    published_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = created_at_column()


class Correction(Base):
    """人工校正：经 answer_effective 视图回流全部指标，同时沉淀为评测集。"""

    __tablename__ = "correction"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    run_date: Mapped[date] = mapped_column(Date)
    answer_id: Mapped[int] = mapped_column(BigInteger)
    field: Mapped[str] = mapped_column(Text)  # mention_position / sentiment
    original_value: Mapped[str | None] = mapped_column(Text)
    corrected_value: Mapped[str | None] = mapped_column(Text)  # mention_position 校正为 NULL = 改判为「未提及」
    corrected_by: Mapped[int | None] = mapped_column(BigInteger)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()


class AttributionAnalysis(Base):
    """运营中心的竞品归因（E-06）：检测完成后按问题 × 天预生成，打开页面不等大模型。"""

    __tablename__ = "attribution_analysis"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    run_date: Mapped[date] = mapped_column(Date)
    question_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, server_default="succeeded")  # succeeded / failed / skipped
    summary: Mapped[str | None] = mapped_column(Text)
    competitor_reason: Mapped[str | None] = mapped_column(Text)
    gap_analysis: Mapped[str | None] = mapped_column(Text)
    gap_type: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[str | None] = mapped_column(Text)
    suggestions: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)  # 校验过的大模型建议
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # 完整结构化输出 + 解析好的证据信源
    error: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()


class Report(Base):
    """复盘报告（G-01 / G-02，迁移 007 建表、015 补列）：起草 → 人工改稿 → 已审 → 发布，只有 published 对客户可见。
    data_snapshot 是起草时算好的全部数字与模型输入，预览、PPT、数字校验、客户端都只读它。"""

    __tablename__ = "report"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(Text)
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    platform_codes: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    status: Mapped[str] = mapped_column(Text, server_default="generating")
    origin: Mapped[str] = mapped_column(Text, server_default="manual")  # manual / scheduled
    content_md: Mapped[str | None] = mapped_column(Text)  # 终稿（人工改过）
    draft_md: Mapped[str | None] = mapped_column(Text)  # 模型初稿
    data_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    data_as_of: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pptx_oss_key: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    reviewed_by: Mapped[int | None] = mapped_column(BigInteger)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    push_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()
