"""竞品归因（《Prompt 设计规范》§3.1）与优化建议（§3.2）、能力降级补算（§3.9）的输出结构。"""

from typing import Literal

from pydantic import BaseModel, Field

GapType = Literal["no_content", "weak_content", "no_brand_binding", "mixed"]
Level = Literal["high", "medium", "low"]


class AttributionOut(BaseModel):
    competitor_reason: str = Field(max_length=400, description="竞品被推荐的具体原因，100 字内，必须引用证据")
    gap_type: GapType
    gap_analysis: str = Field(max_length=400, description="差距分析，100 字内")
    platform_specific: str | None = Field(description="哪个平台有什么特殊倾向；没有则为 null")
    evidence_refs: list[int] = Field(description="引用的信源编号（输入里的 [n]）")
    confidence: Level


SuggestionType = Literal["cited_no_brand", "weak_content", "no_content", "wrong_platform", "negative_coverage"]
SuggestionAction = Literal["generate_rewrite", "generate_enhanced", "create_new", "change_platform", "adjust_title"]


class SuggestionPayload(BaseModel):
    article_url_id: int | None = Field(default=None, description="只能是输入里「本品已有内容」的编号")
    target_keywords: list[str] = Field(default_factory=list)
    target_platform: str | None = Field(default=None, description="平台代码，如 doubao")


class SuggestionItem(BaseModel):
    type: SuggestionType
    text: str = Field(max_length=200, description="建议正文，50 字内，说清做什么和为什么")
    action: SuggestionAction
    payload: SuggestionPayload = Field(default_factory=SuggestionPayload)
    expected_impact: Level


class SuggestionsOut(BaseModel):
    suggestions: list[SuggestionItem] = Field(description="最多 3 条，按预期收益排序；已是理想态时为空数组")


class AnswerFillOut(BaseModel):
    mention_position: int | None = Field(ge=1, le=100, description="本品是第几个被推荐或介绍的品牌；未提及为 null")
    mention_context: str | None = Field(max_length=500, description="提到本品的那句话原文；未提及为 null")
    sentiment: Literal["positive", "negative", "neutral"] | None
