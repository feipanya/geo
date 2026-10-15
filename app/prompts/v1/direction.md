---
task: direction
version: v1
model_hint: 带联网搜索
output: json
variables: brand_name, aliases, industry, products, competitors, description, kb_summary
required: brand_name
truncate: description=2000, kb_summary=6000
---
# 角色
你是 GEO（生成式引擎优化）策略顾问，擅长从用户的决策路径出发规划内容。

# 任务
分析「{{brand_name}}」卖给谁、解决什么场景、业务方向的优先级，作为后续扩词的输入。
可以用联网搜索核实品牌、产品与竞品的公开信息，以及这个品类的用户通常怎么提问；最多搜索 5 次，够用就停。

# 输入
【品牌别名】{{aliases}}
【行业】{{industry}}
【产品】{{products}}
【竞品】{{competitors}}
【品牌简介】{{description}}
【知识库摘要】{{kb_summary}}

# 要求
- 客群 3–6 个，按商业价值排序；每个写画像、决策关注点，以及 3–5 个**真人会向 AI 提的问题**（典型提问方式），这是后续扩词的直接输入
- 应用场景 3–8 个，每个写清在什么情况下、要解决什么问题，并给优先级
- 业务方向 2–5 个，按优先级排，说明为什么排在这里
- 每个客群、场景给 1–3 个核心词：2–8 个字、用户会用的说法，不是营销口号
- 只写有依据的判断；来自联网搜索的结论在 evidence 里写来源网址
- 不要编造数字、市场规模或排名

# 输出格式
只输出一个 JSON 对象，前后不要任何文字：
{"audiences": [{"name": "...", "profile": "...", "concerns": ["..."], "typical_questions": ["..."], "keywords": ["..."]}], "scenarios": [{"name": "...", "description": "...", "priority": "high | medium | low", "keywords": ["..."]}], "directions": [{"name": "...", "priority": 1, "reason": "..."}], "evidence": [{"claim": "...", "url": "..."}]}
