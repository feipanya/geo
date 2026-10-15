---
task: ai_detect
version: v1
model_hint: 便宜
output: json
variables: title, body
required: body
truncate: body=12000
---
# 任务
评估下面这篇中文文章的「AI 味」，即读起来像机器生成的程度。

# 输入
【标题】{{title}}
【正文】
{{body}}

# 评分维度（各 0–20 分，总分 100，分越高越像 AI）
1. cliche 套话密度：开头 / 过渡 / 结尾的空转表达
2. mechanical 结构机械：段落长度均匀、排比堆砌、三段式
3. hollow 信息空洞：形容词多而具体信息少
4. repetitive 表达雷同：同义反复、辞藻堆砌
5. impersonal 缺乏个性：无具体立场、无真实场景

# 规则
- 五个维度都要打分；扣分要给证据，证据必须是逐字摘自正文的原句
- issues 最多 8 条，按影响从大到小排；没有问题的维度不写
- 只评「像不像机器写的」，不评观点对错和文采

# 输出格式（JSON）
{"dimensions": {"cliche": 0, "mechanical": 0, "hollow": 0, "repetitive": 0, "impersonal": 0}, "issues": [{"dimension": "cliche | mechanical | hollow | repetitive | impersonal", "evidence": "原文摘录", "suggestion": "怎么改"}]}
