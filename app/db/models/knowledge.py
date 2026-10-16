"""② 品牌与知识 / ③ 问题与词库（《数据库设计》§4 ②③）。"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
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
    """核心词（词库，《管理端功能设计》§3.3）：语义扩展（F-03）的输入，问题与候选都可挂在核心词下。"""

    __tablename__ = "keyword"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    term: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)  # 品牌核心 / 场景痛点 / 竞品对比 / 品类行业
    heat: Mapped[int | None] = mapped_column(Integer)
    is_brand_word: Mapped[bool] = mapped_column(Boolean, server_default="false")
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
    origin: Mapped[str] = mapped_column(Text, server_default="recommended")  # recommended / expand（F-03）
    keyword_id: Mapped[int | None] = mapped_column(BigInteger)
    category: Mapped[str | None] = mapped_column(Text)
    tier_suggestion: Mapped[str | None] = mapped_column(Text)  # classify 的建议，采纳时作默认值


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
    category: Mapped[str | None] = mapped_column(Text)  # 核心词分类，与 keyword.category 同一套取值
    source: Mapped[str] = mapped_column(Text, server_default="manual")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrandGuideline(Base):
    """品牌口径与禁用语（《管理端功能设计》§3.1）：文章生成与审核前检测都读它。每个品牌一条。"""

    __tablename__ = "brand_guideline"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    tone: Mapped[str | None] = mapped_column(Text)
    must_include: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    forbidden_words: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    updated_at: Mapped[datetime] = created_at_column()


class KbDocument(Base):
    """知识库文档（F-01）：只存抽取出的文本，原文件不留存；切块与向量在 kb_chunk。"""

    __tablename__ = "kb_document"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str | None] = mapped_column(Text)  # upload / url / manual
    url: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="pending")  # pending / processing / ready / failed
    chunk_count: Mapped[int] = mapped_column(Integer, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()


class KbChunk(Base):
    """切块。向量列 embedding 不映射：读写都走 SQL（`CAST(:v AS vector)`、`<=>`），不为它引入 pgvector 包。"""

    __tablename__ = "kb_chunk"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    document_id: Mapped[int] = mapped_column(BigInteger)
    chunk_index: Mapped[int] = mapped_column(Integer)
    heading: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int | None] = mapped_column(Integer)
    embedding_model: Mapped[str | None] = mapped_column(Text)


class DirectionAnalysis(Base):
    """客户方向分析（F-02）：每次分析存一个新版本，页面默认取最新一版。"""

    __tablename__ = "direction_analysis"

    id: Mapped[int] = id_column()
    workspace_id: Mapped[int] = mapped_column(BigInteger)
    brand_id: Mapped[int] = mapped_column(BigInteger)
    audiences: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    scenarios: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    directions: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    evidence: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    search_count: Mapped[int | None] = mapped_column(Integer)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = created_at_column()
