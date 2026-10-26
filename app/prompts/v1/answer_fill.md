---
task: answer_fill
version: v1
model_hint: 便宜
output: json
variables: question, brand_name, brand_aliases, answer_text
required: brand_name, answer_text
truncate: answer_text=12000
---
# 任务
判断下面这段 AI 回答是否提到了品牌「{{brand_name}}」，以及提到时的位置和情感。

# 输入
【品牌别名】{{brand_aliases}}
【提问】{{question}}
【回答原文】
{{answer_text}}

# 规则
- 只有回答里明确出现品牌名或别名才算提及；同音、近似、泛指品类都不算
- 位置 = 本品在回答里是第几个被推荐或介绍的品牌（从 1 开始）；回答没有列举多个品牌时，提及即为 1
- 情感只看回答对本品的态度：正面推荐 positive，指出问题或劝退 negative，客观罗列 neutral
- 没有提及时，三项都为 null

# 输出格式（JSON）
{"mention_position": 1, "mention_context": "提到本品的那句话原文", "sentiment": "positive | negative | neutral"}
