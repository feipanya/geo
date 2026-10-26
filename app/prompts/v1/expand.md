---
task: expand
version: v1
model_hint: 便宜快速
output: json
variables: keyword, count, brand_name, industry, audience, competitors, existing_questions
required: keyword, count, brand_name
truncate: existing_questions=4000
---
# 任务
围绕核心词「{{keyword}}」，生成 {{count}} 个真实用户可能向 AI 提问的问题。

# 输入
【品牌】{{brand_name}}
【行业】{{industry}}
【客群】{{audience}}
【竞品】{{competitors}}
【已有问题（不要生成与这些语义重复的）】{{existing_questions}}

# 约束
- 必须是**真人会向 AI 提的问法**，不是搜索引擎关键词
  ✅「留学生回国就业难怎么办？」
  ❌「留学生 回国 就业」
- 覆盖四类，尽量均衡：品牌核心词 / 场景痛点词 / 竞品对比词 / 品类行业词
- 竞品对比类只用【竞品】里给出的名字；没有给出竞品就不生成这一类
- 与已有问题语义重复的不要生成，生成的问题彼此之间也不要重复
- 不要生成品牌自夸式问题（如「XX为什么这么好」），真人不这么问
- 只有品牌核心词一类带品牌名，其余三类不带

# 输出格式（JSON）
{"questions": [{"text": "...", "category": "brand_core | scene_pain | competitor_compare | category_industry"}]}
