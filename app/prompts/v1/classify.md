---
task: classify
version: v1
model_hint: 便宜
output: json
variables: brand_name, competitors, industry, questions
required: brand_name, questions
truncate: questions=8000
---
# 任务
给下面每个问题打两个标签：核心词分类和监测层级建议。

# 输入
【品牌】{{brand_name}}
【竞品】{{competitors}}
【行业】{{industry}}
【问题（每行一个，行首是编号）】
{{questions}}

# 分类（category）
- brand_core：直接问到本品牌
- competitor_compare：在本品与竞品之间比较，或直接问某个竞品
- scene_pain：从具体场景或痛点出发，不点名品牌
- category_industry：品类、行业层面的泛问题（推荐、排行、怎么选）

# 层级建议（tier）
- core：商业意图高、直接影响选择的问题（推荐哪家、怎么选、某品牌怎么样）
- important：需求明确、但离做决定还差一步的问题
- longtail：信息类、边缘场景的问题
- 不要建议 control（对照组由人工指定）

# 输出格式（JSON）
{"items": [{"id": 1, "category": "brand_core | scene_pain | competitor_compare | category_industry", "tier": "core | important | longtail", "reason": "一句话理由"}]}
