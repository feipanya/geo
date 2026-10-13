"""⑥ 分析 / ⑦ 内容（《数据库设计》§4 ⑥⑦）。M2 先映射外部文章登记、引用追踪与人工校正用到的表。"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, Date, DateTime, Text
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
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ArticleUrl(Base):
    """进入引用追踪的已发布链接：系统内发布由 F-14 自动写入，系统外发布由 F-18 登记。"""

    __tablename__ = "article_url"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    article_id: Mapped[int | None] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    platform_type: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    url_normalized: Mapped[str] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_referenced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_cited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_mention_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    link_status: Mapped[str] = mapped_column(Text, server_default="ok")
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
