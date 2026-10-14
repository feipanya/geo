"""② 品牌与知识 / ③ 问题与词库（《数据库设计》§4 ②③）。"""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, Text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, created_at_column, id_column


class BrandAlias(Base):
    __tablename__ = "brand_alias"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    alias: Mapped[str] = mapped_column(Text)
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = created_at_column()


class Competitor(Base):
    __tablename__ = "competitor"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    vs_product_id: Mapped[int | None] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(Text)
    intro: Mapped[str | None] = mapped_column(Text)
    domains: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    is_auto_found: Mapped[bool] = mapped_column(Boolean, server_default="false")
    is_confirmed: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime] = created_at_column()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CompetitorAlias(Base):
    __tablename__ = "competitor_alias"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    competitor_id: Mapped[int] = mapped_column(BigInteger)
    alias: Mapped[str] = mapped_column(Text)


class OwnedDomain(Base):
    """自有内容域名清单：信源四象限诊断与三色标记的前提。"""

    __tablename__ = "owned_domain"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    domain: Mapped[str] = mapped_column(Text)
    url_prefix: Mapped[str | None] = mapped_column(Text)
    platform_type: Mapped[str] = mapped_column(Text)
    account_name: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()


class Keyword(Base):
    """核心词（词库）。M3 只读计数，语义扩展（F-03）随 M4 上线。"""

    __tablename__ = "keyword"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    term: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()


class QuestionCandidate(Base):
    """recommendedQuestions 回流的候选问题（B-20）：去重、计频次、记来源平台，人工采纳后才进正式问题库。"""

    __tablename__ = "question_candidate"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    text: Mapped[str] = mapped_column(Text)
    source_platform: Mapped[str | None] = mapped_column(Text)  # 第一次出现的平台
    platforms: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    occurrence_count: Mapped[int] = mapped_column(Integer, server_default="1")
    first_seen_at: Mapped[datetime] = created_at_column()
    last_seen_at: Mapped[datetime] = created_at_column()
    status: Mapped[str] = mapped_column(Text, server_default="pending")  # pending / adopted / rejected


class Question(Base):
    __tablename__ = "question"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    cluster_id: Mapped[int | None] = mapped_column(BigInteger)
    keyword_id: Mapped[int | None] = mapped_column(BigInteger)
    text: Mapped[str] = mapped_column(Text)
    tier: Mapped[str] = mapped_column(Text, server_default="longtail")
    use_reasoning: Mapped[bool] = mapped_column(Boolean, server_default="false")
    region_code: Mapped[str | None] = mapped_column(Text)
    heat: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(Text, server_default="manual")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
