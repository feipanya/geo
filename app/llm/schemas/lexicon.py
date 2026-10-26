"""词库相关任务的输出结构：客户方向分析（《Prompt 设计规范》§3.7）、语义扩展（§3.4）、问题分类（§3.5）。"""

from typing import Literal

from pydantic import BaseModel, Field

Category = Literal["brand_core", "scene_pain", "competitor_compare", "category_industry"]
Tier = Literal["core", "important", "longtail"]


class Audience(BaseModel):
    name: str = Field(max_length=60)
    profile: str = Field(max_length=600, description="画像")
    concerns: list[str] = Field(max_length=10, description="决策关注点")
    typical_questions: list[str] = Field(min_length=1, max_length=10, description="真人会向 AI 提的问题")
    keywords: list[str] = Field(max_length=6, description="核心词，2–8 个字")


class Scenario(BaseModel):
    name: str = Field(max_length=60)
    description: str = Field(max_length=600)
    priority: Literal["high", "medium", "low"]
    keywords: list[str] = Field(max_length=6)


class Direction(BaseModel):
    name: str = Field(max_length=60)
    priority: int = Field(ge=1, le=10)
    reason: str = Field(max_length=600)


class Evidence(BaseModel):
    claim: str = Field(max_length=400)
    url: str = Field(max_length=2000)


class DirectionOut(BaseModel):
    audiences: list[Audience] = Field(min_length=1, max_length=8)
    scenarios: list[Scenario] = Field(max_length=12)
    directions: list[Direction] = Field(max_length=8)
    evidence: list[Evidence] = Field(default_factory=list, max_length=30)


class ExpandItem(BaseModel):
    text: str = Field(min_length=4, max_length=120)
    category: Category


class ExpandOut(BaseModel):
    questions: list[ExpandItem] = Field(max_length=80)


class ClassifyItem(BaseModel):
    id: int = Field(description="输入里的编号")
    category: Category
    tier: Tier
    reason: str = Field(max_length=200)


class ClassifyOut(BaseModel):
    items: list[ClassifyItem] = Field(max_length=100)


# ---- AI 味检测（§3.6）：维度分由代码截到 0–20 再求和，不让模型算总分 ------------------------------------

Dimension = Literal["cliche", "mechanical", "hollow", "repetitive", "impersonal"]


class AiDimensions(BaseModel):
    cliche: int
    mechanical: int
    hollow: int
    repetitive: int
    impersonal: int


class AiIssue(BaseModel):
    dimension: Dimension
    evidence: str = Field(max_length=400)
    suggestion: str = Field(max_length=400)


class AiDetectOut(BaseModel):
    dimensions: AiDimensions
    issues: list[AiIssue] = Field(max_length=12)
