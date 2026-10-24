# GEO 系统 · API 接口规范

> FastAPI 实现，运行时以自动生成的 OpenAPI 为准；本文档定义**约定与端点清单**，用于开发前的范围确认。
> 前端类型用 `openapi-typescript` 从 OpenAPI 生成，避免手写字段对不上。
> 更新于 2026-10-10（文件签名 URL；MFA 恢复码；异步任务落表；回调日志要求）。
> 更新于 2026-10-13（M2 已实现的端点按实际路径修正，标「M2」；与原清单不同的地方逐条说明）。
> 更新于 2026-10-13（M3 开工：运营中心、竞品与信源、候选池、效果归因、系统管理各端点的计划路径，标「M3」）。
> 更新于 2026-10-15（M4 开工：知识库、方向分析、词库、文章生成、审核、发布、文章库、Prompt 与路由、分区与备份各端点的计划路径，标「M4」）。
> 更新于 2026-10-19（M5 开工：用户管理、告警测试、到期列表、交付设置、复盘报告、客户只读端各端点的计划路径，标「M5」）。
> 更新于 2026-10-20（M5 第 5 批：复盘报告的管理端与客户端接口按实际实现修正——下载直接返回文件字节，不给签名链接）。
> 更新于 2026-10-20（M5 第 6 批：导出限流与审计日志、客户推送渠道、发布即推送与重新推送按实现补全）。

---

## 1. 通用约定

### 1.1 命名空间

| 前缀 | 用途 | 访问角色 |
|---|---|---|
| `/api/auth/*` | 认证 | 公开 / 已登录 |
| `/api/admin/*` | 管理端业务 | owner / operator / reviewer |
| `/api/system/*` | 系统管理 | **仅 owner** |
| `/api/client/*` | 客户只读 | client（M5：客户账号访问 `/api/admin/*`、`/api/system/*` 一律 403） |
| `/hook/*` | 外部回调 | 密钥校验 |

> **客户端接口独立实现，不复用管理端接口再过滤字段**——那样极易漏字段泄露。

### 1.2 认证

- **Access Token**：JWT，15 分钟有效，`Authorization: Bearer <token>`
- **Refresh Token**：HttpOnly Cookie，7 天，存 `user_session` 表（支持强制下线）
- owner 角色强制 MFA

### 1.3 workspace 作用域

管理端资源路径显式携带：`/api/admin/workspaces/{workspace_id}/...`

后端 `get_scoped_session(workspace_id)` 校验当前用户对该 workspace 的角色，并 `SET LOCAL app.workspace_id`。**路径里的 workspace_id 只是路由，权限判定一律在后端做。**

### 1.4 分页

请求：`?page=1&page_size=20&sort=-created_at`

响应：

```json
{ "items": [], "total": 1234, "page": 1, "page_size": 20 }
```

`page_size` 上限 200；导出类接口另走异步任务。

### 1.5 错误格式

```json
{ "code": "QUOTA_EXCEEDED", "message": "本月检测配额已用尽", "detail": {"used": 5000, "quota": 5000} }
```

| HTTP | 场景 |
|---|---|
| 400 | 参数错误 |
| 401 | 未认证 / Token 过期 |
| 403 | 无权限（**跨 workspace 访问统一返回 404，不暴露资源存在性**） |
| 404 | 不存在 |
| 409 | 冲突（幂等键重复、状态机不允许） |
| 422 | 业务校验失败 |
| 429 | 限流 |
| 500 | 服务端错误 |

### 1.6 其它约定

- **时间**：出入参一律 ISO8601 带时区（`2026-09-09T02:00:00+08:00`）；`run_date` 用 `YYYY-MM-DD`
- **金额**：字符串形式的 Decimal（`"589.4000"`），避免 JS 浮点精度丢失
- **幂等**：写操作支持 `Idempotency-Key` 请求头
- **聚合优先**：一个页面一次请求拿全，不要 5 个串行（跨境每来回 100ms）
- **文件访问**：截图、导出文件、报告文件一律返回**签名 URL（10 分钟有效）**，签名前按当前用户权限校验；不返回 OSS 永久地址（《技术方案》§5）

---

## 2. 认证

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/login` | 邮箱 + 密码 +（MFA 码 **或** 一次性恢复码）。返回 `{access_token, token_type, expires_in, user_type}`（M5 起带 `user_type`：前端据此把客户账号直接送进客户视图，不先去调管理端接口） |
| POST | `/api/auth/refresh` | 刷新 access token（返回同上） |
| POST | `/api/auth/logout` | 吊销当前会话 |
| GET | `/api/auth/me` | 当前用户、角色、可访问 workspace 列表 |
| POST | `/api/auth/invitation/accept` | 凭邀请 token 设置密码（M5：撤销的、被同一邮箱同一角色的新邀请取代的链接 422 `INVITATION_INVALID`；账号类型不符或客户账号已绑定别的客户 409） |
| POST | `/api/auth/password/change` | 修改密码 |
| POST | `/api/auth/mfa/setup` · `/verify` | 二次验证；`verify` 成功时返回 10 个恢复码，**只展示这一次** |
| POST | `/api/auth/mfa/recovery-codes` | 重新生成恢复码（旧码全部作废；需当前 MFA 码） |

> 恢复码登录、恢复码重新生成都写审计日志。恢复码和 CLI 重置（`app.cli reset-mfa`）是 owner 丢失 MFA 设备时仅有的两条路（《运维手册》§3.13）。

---

## 3. 管理端 · 总览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/admin/overview/cross-workspace` | **跨客户总览**（M2）：各客户 × 品牌近 N 日指标 + 显著性环比 + 配额 + 待办数 + 健康状态，**异动 TOP5、待办、成本概览在同一个响应里**（一页一次请求，2026-10-13 确认） |
| GET | `/api/admin/overview/anomalies` | 今日异动 TOP N —— M2 并入 cross-workspace，单独端点暂不提供 |
| GET | `/api/admin/overview/todos` | 跨客户待办聚合 —— 同上 |
| GET | `/api/admin/workspaces/{ws}/overview` | 单客户概览 + 七步引导完成状态（M3）：核心词数、问题数、本月监测次数、各品牌当前提及率与平均排名；七步各自的完成判定在后端算 |
| GET | `/api/admin/workspaces` | 当前用户可访问的客户及其品牌，供客户切换器（M2） |
| GET | `/api/admin/status-bar` | 全局条：今日任务进度 · API 余额与提交暂停（仅 owner）· 近 24 小时告警（M2） |
| GET | `/api/admin/dicts/platforms` | 已启用的平台字典，监测配置页用（M2） |

以上跨客户接口只给内部账号（客户账号 403）。看了哪些客户的数据照样按 用户 × 客户 × 天 记审计。

---

## 4. 管理端 · 策略准备

### 知识库

| 方法 | 路径 |
|---|---|
| GET/POST | `/api/admin/workspaces/{ws}/brands` |
| GET/PATCH/DELETE | `/api/admin/workspaces/{ws}/brands/{id}` |
| GET/POST/DELETE | `.../brands/{id}/aliases` |
| GET/POST/PATCH/DELETE | `.../brands/{id}/products` |
| GET/POST/PATCH/DELETE | `.../brands/{id}/competitors` |
| GET | `.../brands/{id}/competitors/discovered` — ★ 竞品自动发现（M3）：`allRankings` 里出现过、还没登记的品牌，按出现次数排 |
| POST | `.../brands/{id}/competitors/discovered/resolve` — `{name, decision: confirm \| ignore}`（M3） |
| GET/POST/DELETE | `.../brands/{id}/owned-domains` — ★ 自有域名清单 |
| GET/PUT | `.../brands/{id}/guideline` — 品牌口径与禁用语（M4 已实现：`tone`、`must_include[]`、`forbidden_words[]`，整体覆盖保存；两个列表去空白去重，同一说法既必须又禁用 400） |
| GET/POST | `.../brands/{id}/kb-documents` — 知识库文档列表 / 新建（M4：JSON 建「链接」或「手填」两类，返回文档与入库任务的 `task_id`） |
| POST | `.../brands/{id}/kb-documents/upload` — 上传文件（M4：multipart，txt / md / docx / pdf，单个 ≤ 10 MB；同一品牌下内容相同的文档 409 并给出已有文档） |
| GET/DELETE | `.../brands/{id}/kb-documents/{document_id}` — 详情（抽取出的文本、切块）/ 删除（连同切块） |
| POST | `.../brands/{id}/kb-documents/{document_id}/reprocess` — 重新切分与嵌入（M4，异步） |
| GET | `.../brands/{id}/kb-search?q=&keywords=&k=` — 知识库试检索（M4：与文章生成用同一套 RAG，返回片段、得分与检索方式 `vector` / `keyword` / `empty`，退化为关键词时给出原因）<br>（M4 已实现本节知识库全部端点；列表同时返回检索方式与有向量的切块数；链接抓取失败、内容与已有文档重复时，文档状态为 `failed` 并写明原因） |

### 客户方向分析

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `.../brands/{id}/direction/analyze` | 触发分析（异步，返回 task_id；M4：联网搜索，每次最多 5 次） |
| GET | `.../brands/{id}/direction` | 客群分类、应用场景、业务方向（M4：默认最新一版，`?analysis_id=` 看历史版本，同时返回版本列表与词库里已有的核心词；带联网依据与搜索次数） |
| POST | `.../brands/{id}/direction/to-keywords` | 一键转核心词（M4：`{keywords: [{term, category}]}`，已存在的跳过，返回新建与跳过的） |

> M4 已实现本节三个端点。分析与扩展都是异步任务，同一品牌（扩展是同一核心词）上还在排队或运行的同类任务不重复创建，409 `JOB_RUNNING`。

### 词库

| 方法 | 路径 |
|---|---|
| GET/POST | `.../brands/{id}/keywords` — 核心词列表（M4：带衍生问题数与待采纳候选数）/ 新建 |
| PATCH/DELETE | `.../brands/{id}/keywords/{keyword_id}` — 改分类、热度 / 删除（问题与候选上的关联置空） |
| POST | `.../brands/{id}/keywords/{keyword_id}/expand` — 语义扩展（异步；M4：`{count}`，结果进候选池 `origin='expand'`，入池前去重） |
| GET/POST/PATCH/DELETE | `.../brands/{id}/questions` |
| POST | `.../questions/batch-tier` — 批量改 tier |
| GET | `.../brands/{id}/questions/duplicates` — 相似度去重建议（M4：按相似度分组，每组建议保留一条，给出相似度） |
| POST | `.../brands/{id}/questions/dedupe` — 合并重复问题（M4：`{keep_id, remove_ids}`，被合并的软删除，历史检测数据保留） |
| GET | `.../brands/{id}/question-candidates` — ★ recommendedQuestions 候选池（M3：去重、计频次、记来源平台） |
| POST | `.../brands/{id}/question-candidates/{candidate_id}/adopt` · `/reject`（M3：采纳即建问题，`source='recommended'`，层级默认长尾。M4：语义扩展来的候选 `source='expand'`、带上核心词与分类；请求体可带 `tier`，不带时用分类建议，没有建议用长尾） |
| POST | `.../brands/{id}/question-candidates/adopt-batch` · `/reject-batch`（M4：`{ids, tier?}`，批量勾选加入监控） |
| POST | `.../brands/{id}/question-candidates/classify` — 候选分类与层级建议（M4，异步，只处理还没有建议的待处理候选，每次最多 200 条） |

> M4 已实现本节词库相关端点。候选列表新增 `?origin=recommended|expand`、`?keyword_id=` 筛选，每条带来源、核心词、分类、层级建议，待处理的标出正式库里最相近的问题（相似度 ≥ 0.6）；`unclassified` 是本品牌还没有分类建议的待处理候选数，不随筛选变化。批量采纳逐条处理，已处理过或正式库里已有相同问题的跳过并列出，不中断。

> 竞品自动发现原计划是入库时预先写「待确认」的竞品行，再 `POST .../competitors/{cid}/confirm`。实现时改为现算（M3）：待确认队列 = 排名里出现过、竞品表里还没有同名记录的品牌。确认即建竞品（`is_auto_found`），忽略即建一条已删除的标记行，之后不再出现。这样入库路径不用为「同名竞品并发插入」加锁，忽略过的品牌也不会被反复推荐。

---

## 5. 管理端 · 监测运营

### 问题管理与成本预估

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/PUT | `.../brands/{id}/monitor-configs` | 按 tier 的平台/模式/频率配置 |
| POST | `.../monitor-configs/estimate-cost` | **★ 实时成本预估**（改参数即调，右侧显示"预计 ¥589/月"） |
| POST | `.../brands/{id}/monitor/run-now` | 手动触发一次（补数据） |
| POST | `.../brands/{id}/monitor/pause` · `/resume` | |

**`estimate-cost` 响应**：

```json
{
  "monthly_calls": 4740,
  "monthly_cost": "589.4000",
  "breakdown": [
    {"tier":"core","calls":1800,"mode":"reasoning_search","unit_price":"0.1800","cost":"324.0000"}
  ],
  "quota": {"limit": 6000, "used": 1200, "will_exceed": false}
}
```

### 问题监测

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `.../brands/{id}/monitor/dashboard` | 指标看板（M2）：提及率、平均排名、Top1/3/10、负面率、情感；每个比率带分子分母与显著性环比；按平台 / 层级拆分；对照组基线 |
| GET | `.../brands/{id}/monitor/answers` | 问答明细列表（M2）：`days` 或 `start`/`end`，按平台、层级、问题、是否提及、四象限筛选 |
| GET | `.../brands/{id}/monitor/answers/{answer_id}` | 单条详情 + **信源三色标记**（M2） |
| GET | `.../brands/{id}/monitor/trends` | 趋势（M2）：四种指标的日值与 7 日滚动值一次返回，**含数据断层标记** |
| GET | `.../brands/{id}/monitor/corrections/queue` | 人工校正随机抽检队列（M2，见下） |
| GET | `.../brands/{id}/monitor/corrections/accuracy` | 按平台 × 字段的供应商判定准确率（M2） |
| GET | `.../brands/{id}/monitor/competitors` | 竞品排名 + 正负面关键词标签（M3）：本品按有效值（校正优先），竞品按 `allRankings`；负面词带「生成应对内容」入口 |
| GET | `.../monitor/sources` | 信源分析 —— 并入 `tracking/platform-weights`（M3） |
| GET | `.../brands/{id}/monitor/videos` | 视频统计 + 结论式提示（M3）：结论按规则生成，如「豆包 96% 的视频引用来自抖音」 |
| GET | `.../brands/{id}/monitor/corrections/accuracy-trend?weeks=12&field=mention_position&end=` | 校正准确率趋势，按平台 × 周（M3 已实现，E-15）：按回答的检测日期分周，默认截止到该品牌最近有数据的一天；供应商判定与本地模型补算（`judge = provider / llm`）分开；没有抽检的周 `accuracy` 为 null，不是 0 |
| POST | `.../brands/{id}/monitor/answers/{answer_id}/correct` | 人工校正（M2）：`{field, value, note}`；提交与原判定相同的值 = 确认无误，计入准确率 |

> 人工校正原计划放在 `/api/system/corrections/*`（仅 owner）。实现时改到品牌下（2026-10-13 确认）：reviewer、operator 也有校正权限（`correct_answer`），按客户作用域走 RLS 更稳妥。跨客户的校正队列 M3 已加在 `/api/system/corrections/queue`（仅 owner，只抽试用 / 正式 / 暂停中的客户），校正照样提交到各品牌下的端点。

**`answers/{id}` 的信源部分**（三色标记在后端算，前端只渲染）：

```json
{
  "references": [
    {
      "title": "…", "url": "…", "domain": "zhuanlan.zhihu.com",
      "is_cited": true,
      "owner_type": "own",
      "matched_article_id": 123,
      "quadrant": "cited_no_brand"
    }
  ]
}
```

### 运营中心 ★★

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `.../brands/{id}/operation/daily?run_date=` | 问题列表 + 环比 + 状态标记（M3） |
| GET | `.../brands/{id}/operation/daily/{question_id}?run_date=` | 展开详情：摘要 / 竞品归因 / 建议 / 证据链（M3） |
| POST | `.../brands/{id}/operation/actions` | **一键执行建议**（M3）：`{run_date, question_id, key}` → 建内容任务，返回 `article_id`；重复点击返回已有任务 |
| POST | `.../brands/{id}/operation/negative-keywords/to-task` | **★ 负面词一键转内容任务**（M3）：`{keyword, days}`，带上负面词、相关问题、被引用的负面信源 |
| POST | `.../brands/{id}/operation/attributions/regenerate` | 重新生成某个问题某天的归因（M3）：`{run_date, question_id}`，异步，返回 `task_id`（`GET /api/admin/tasks/{task_id}` 查进度）；只做核心层问题；失败时保留原来成功的结果；会产生大模型费用 |

> 归因每天在核心层全部检测完成后自动预生成（每个问题一次调用），平时不需要手动触发；详情里 `attribution.status` 为 `succeeded` / `failed` / `skipped`（各平台都把本品排第一），还没生成时为 `null`。
>
> 与原清单的差别（M3）：规则建议是打开时现算的，不落库，所以没有建议 id——一键执行传 `key`（每条建议在响应里带），后端按同一规则重算出这条建议再执行，不信任前端传来的动作与参数。负面词放进请求体，避免中文与特殊字符进路径。一键动作的产物是「内容任务」（`article` 的 `draft` 行、正文为空），M4 在其上生成正文（《开发执行方案》§6 M3 口径 1）。

**`daily/{question_id}` 响应**：

```json
{
  "summary": "昨日 3 平台检测 9 次，提及 6 次，平均排名 2.3。近 7 日提及 39/63（61.9%），前 7 日 45/63（71.4%），变化在波动范围内…",
  "competitor_reason": "竞品 A 被推荐主因是被引用了 3 篇对比评测…",
  "gap_analysis": "本品在豆包平台无任何信源覆盖",
  "suggestions": [
    {"key":"cited_no_brand","source":"rule","type":"cited_no_brand","text":"强化品牌与观点绑定",
     "action":"generate_rewrite","payload":{"article_url_ids":[123],"platforms":["doubao"]},
     "task_id":null}
  ],
  "evidence": {"screenshot_url":"…","share_url":"…","answer_id":456,
               "detected_at":"…","model":"doubao"}
}
```

---

## 6. 管理端 · 内容闭环

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `.../brands/{id}/search-keywords/graph` | **★ 检索词图谱**（M2）：词频排行 + 同一问题在各平台的改写词；M3 增加改写模式分析（`platform_patterns`：各平台检索词命中推荐 / 对比 / 评测 / 价格 / 年份 / 方法 / 本品名 / 竞品名 / 照搬原问题的个数，分母是该平台检索词总数；`insights`：规则结论，样本 ≥ 20 且高出其他平台平均 15 个百分点才写；每个问题的 `shared` / `union` 跨平台重合度） |
| GET | `.../brands/{id}/search-keywords/gaps` | **★ 内容缺口**（M2）：高频但信源里从没出现过我的内容、也没有文章以它为目标的检索词 |
| POST | `.../search-keywords/{kw}/to-article` | 缺口一键建选题（不再单独做：M3 的 `search-keywords/to-task` 先建内容任务，M4 在任务上直接生成） |
| GET | `.../brands/{id}/tracking/articles` | 作品引用追踪列表（M2）：被搜到 / 被引用 / 被引率 / 收录滞后期 / 每日被引 |
| POST | `.../brands/{id}/tracking/articles` | **外部已发布文章登记**（F-18，M2）：URL、标题、发布时间（必须带时区）、目标问题 |
| GET/PATCH/DELETE | `.../brands/{id}/tracking/articles/{article_url_id}` | 详情（引用趋势、按平台、目标问题上的四象限、滞后期、最近引用）/ 改标题等 / 取消追踪（M2） |
| GET | `.../brands/{id}/tracking/quadrants` | 四象限汇总（M2）：整体 / 按平台 / 按问题 |
| GET | `.../brands/{id}/tracking/platform-weights` | **★ 信源平台权重表**（M3）：AI 平台 × 信源域名的被引次数 / 出现次数，带三色归属 |
| GET | `.../brands/{id}/tracking/lag-stats` | 收录滞后期按平台汇总（M3，E-12）：发文 → 首次被搜到 / 被引用 / 带来提及的天数中位数与样本数 |
| GET | `.../brands/{id}/tracking/before-after/{article_url_id}` | 效果归因（M3，E-13）：发文前 7 天 vs 后 14 天，扣除对照组基线，标注置信度与理由 |
| POST | `.../brands/{id}/search-keywords/to-task` | 缺口一键建选题（M3）：`{keyword}` → 内容任务（原计划 M4 随文章生成上线，改为先建任务） |
| GET | `.../brands/{id}/content-tasks` | 内容任务列表（M3）：一键动作产生的待生成任务 |
| DELETE | `.../brands/{id}/content-tasks/{article_id}` | 取消内容任务（M3，软删除） |
| POST | `.../brands/{id}/articles/generate` | 生成文章（异步，M4）：`{article_id?, question_id?, keywords?, platform?, word_count?, target_message?}`。带 `article_id` 时在已有内容任务上生成（只能是没有正文的 draft），否则新建一篇（手动入口）；上下文（检索词、RAG、口径、诊断结论）由服务端组装 |
| GET | `.../brands/{id}/articles` | 文章库（M4：`?status=` 逗号分隔；`sort=effect&days=30` 只列已发布（有追踪链接）的、按效果排序——近 N 天被引次数 → 带来的提及变化（发文前后、扣除对照组）→ 收录滞后期，每篇带 `effect: {urls, published, referenced, cited, cited_with_mention, days_to_cited, net_change_pp, confidence, quadrant}`，一篇多个链接时相加 / 取最短，`quadrant` 是到过的最好象限；默认按更新时间、不算效果） |
| GET/PATCH/DELETE | `.../brands/{id}/articles/{article_id}` | 详情（含来源上下文、引用的知识库片段、检测结果 `check`、检测是否对应当前稿 `check_current`、正在跑的检测 `checking`、当前用户能否改 `can_edit` / 能否审核 `can_review`）/ 改标题、正文、备选标题（每次保存写一条修改留痕；已提交审核的稿只有审核人能改）/ 软删除 |
| POST | `.../brands/{id}/articles/{article_id}/check` | 重新跑审核前自动检测（M4，异步；生成完成后会自动跑一次） |
| POST | `.../brands/{id}/articles/{article_id}/submit-review` | 提交审核（M4：检测没跑完、或检测后又改过稿，409 `CHECK_REQUIRED`；检测标红不拦，由审核员决定） |
| POST | `.../brands/{id}/articles/{article_id}/approve` · `/reject` | 审核（`REVIEW_ARTICLE`，只能审待审核的稿；approve 同样要求检测对应当前稿，否则 409 `CHECK_REQUIRED`；reject 必须带 `reject_category`：`fact_error` / `tone_mismatch` / `structure` / `ai_flavor` / `compliance`，缺了或不在五类里 400，可附 `reject_reason`）。每次决定写一条审核记录；文章上只留最近一次结论 |
| GET | `.../brands/{id}/articles/{article_id}/revisions` | 修改留痕（M4：每条带 diff 与按字计的增删量；`?revision_id=` 取快照，用于对比模型初稿与终稿） |
| POST/DELETE | `.../brands/{id}/articles/{article_id}/images/{slot}` | 上传 / 移除配图（M4：multipart，jpg / png / webp ≤ 5 MB，存 OSS，按签名 URL 展示） |
| GET | `.../brands/{id}/articles/{article_id}/export` | 导出（M4：`?format=docx` 下载 Word；`markdown` / `text` / `wechat` 返回 `{content}` 供一键复制，`wechat` 为内联样式的公众号 HTML） |
| GET | `.../brands/{id}/articles/{article_id}/images/{slot}` | 读取配图（M4：鉴权后返回图片内容，前端转 data URL 显示；开发环境的本地存储没有可访问的链接） |
| — | （说明） | M4 第 3 批已实现：生成、列表（`?status=` 逗号分隔）、详情、编辑、删除、修改留痕、配图上传 / 移除 / 读取、导出。读权限：运营与审核员（客户角色看不到未发布的稿子）；写权限：`GENERATE_ARTICLE`，只能改草稿与被打回的稿子；待审核的稿只有审核员能改（审核台）。第 4 批已实现：检测、提交审核、通过、打回、审核统计 |
| GET | `.../brands/{id}/articles/review-stats` | **打回原因分布 → prompt 迭代依据**（M4：`?days=`（7 – 365，默认 90）；返回 `{days, reviewed, rejected, by_category: [{category, count}], by_version: [{prompt_version, model, reviewed, rejected, reject_rate, avg_chars_changed}]}`，`reviewed` 按审核决定计——同一篇打回后再通过算两次；`avg_chars_changed` 是每次决定时模型初稿之后累计的人工增删字数的平均） |
| GET/POST | `.../brands/{id}/publish-accounts` | 发布账号与节奏限流配置（M4：`{platform_type, account_name, daily_limit 1–50（默认 3）, min_interval_minutes 0–1440（默认 120）}`；同一平台下账号名重复 409 `DUPLICATE`；列表带待发布 / 已发布条数） |
| PATCH | `.../brands/{id}/publish-accounts/{account_id}` | 改名、改限流、停用 / 启用（M4：改限流不回头动已有排期；停用的账号不能再排，已有排期照常提醒） |
| GET/POST | `.../brands/{id}/publish-plans` | 排期（M4：`GET ?from=&to=&status=` 日历数据，`from` / `to` 是北京时间的业务日（默认前 7 天到后 30 天，最长 93 天），默认不含已取消；`POST {article_id, account_id, scheduled_at}`（必须带时区，不能排到过去，容忍 10 分钟，否则 422 `PAST_TIME`），审核通过 / 已排期 / 已发布的文章都能排（同一篇可以排到多个账号，同一账号一条有效排期，重复 409 `DUPLICATE`；其它状态 409 `NOT_APPROVED`），文章与账号不属于该品牌 422、账号停用 422 `ACCOUNT_INACTIVE`；**后端强校验节奏限流**，超限 409 `RATE_LIMIT`，`detail` 与 `validate` 的返回同结构。每条排期带 `due`（到点未回填）、`overdue`（过点 24 小时未回填）与回填后的 `article_url_id`） |
| POST | `.../brands/{id}/publish-plans/validate` | 限流预检（M4：同 `POST` 的请求体，改期时加 `plan_id` 排除自己；只校验不创建。返回 `{ok, reasons, day_count, daily_limit, min_interval_minutes, nearby: [{id, article_id, title, at, status, same_day, too_close}]}`：同一业务日的有效排期数不含本条，已发布的按实际发布时间、待发布的按排期时间算，间隔跨天也算） |
| PATCH | `.../brands/{id}/publish-plans/{plan_id}` | 改期 / 换账号（M4：`{scheduled_at?, account_id?}`，只能改待发布的，同样校验限流；改了时间重新提醒） |
| POST | `.../brands/{id}/publish-plans/{plan_id}/cancel` | 取消排期（M4：文章没有其它有效排期时退回「审核通过」） |
| POST | `.../brands/{id}/publish-plans/{plan_id}/complete` | **★ 回填发布链接 = 完成发布**（M4，F-14 / F-15）：`{url, published_at?}`，规范化后自动登记 `article_url`（带账号与平台）进引用追踪，同一事务里重算该品牌历史信源；不是 http(s) 链接 422 `BAD_URL`、短链 422 `SHORT_LINK`、发布时间晚于现在 422 `FUTURE_TIME`（默认现在）；链接已被登记过（含 F-18 外部登记）409 `URL_TAKEN`；排期已完成或取消 409 `NOT_SCHEDULED` |
| GET | `.../brands/{id}/publish-plans/due` | 到点未回填的排期（M4：最早的在前；过点 24 小时的也进总览待办） |
| — | （说明） | M4 第 5 批已实现以上发布端点。权限 `SCHEDULE_PUBLISH`（owner、operator）；**先认品牌再认权限**：别的客户的品牌一律 404，本客户的审核员与客户 403 |

---

## 7. 管理端 · 报告

与文章一样放在品牌下（`/api/admin/workspaces/{ws}/brands/{brand_id}/reports`）。M5 第 5 批已实现除 `send` 外的全部端点。权限：读给能写稿的运营与审核员（`GENERATE_ARTICLE` 或 `REVIEW_ARTICLE`）；起草、改稿、重新起草 `GENERATE_ARTICLE`；标记已审 `REVIEW_ARTICLE`；发布、撤回与推送只给 owner（发布即对客户可见）。**先认品牌再认权限**：别的客户的品牌一律 404，本客户没有权限 403。状态：`generating` → `draft` → `reviewed` → `published`，另有 `failed`（起草任务被清理而报告还停在起草中的，按任务状态显示为 `failed`）。

| 方法 | 路径 |
|---|---|
| GET | `.../reports?limit=100` — 列表：按周期倒序、同周期按版本倒序，每项 `{id, title, period_start, period_end, platforms, version, status, origin, error, created_by, created_at, updated_at, reviewed_at, published_at}`（`created_by` 是起草人的显示名） |
| POST | `.../reports` — 起草：`{period_start, period_end, platforms?, title?}` → 202 `{report_id, task_id}`。会调用一次模型；周期晚于今天 422 `FUTURE_PERIOD`、超过 92 天 422 `PERIOD_TOO_LONG`、结束早于开始 422 `BAD_PERIOD`、未知平台 422 `BAD_PLATFORM`；同一品牌同一周期正在起草 409 `JOB_RUNNING`。同一周期再起草版本号顺延；标题不传则为「品牌 复盘报告（开始 至 结束）」 |
| GET | `.../reports/{report_id}` — 详情：列表字段 + `brand_name`、`delivery_name`（交付品牌，预览与 PPTX 页脚用）、`content_md`（终稿）、`draft_md`（模型初稿）、`model`、`prompt_version`、`reviewed_by`、`data_as_of`、`task_id`（起草中时）、`view`（图表与数据表，与客户端同一个模型 `ClientReportView`）、`next_plan`（下期计划素材，只在管理端）、`llm_inputs`（本次模型输入，数字校验以它为准）、`checks: {numbers: [{value, context}], traces: [{word, context}]}`（按当前正文现算）、`versions`（同一周期全部版本 `{id, version, status}`） |
| PATCH | `.../reports/{report_id}` — `{title?, content_md?}`，返回详情。已审的改稿退回 `draft`；已发布、起草中、失败的 409 `NOT_EDITABLE`（已发布的要改先撤回）；空标题 422 `EMPTY_TITLE` |
| POST | `.../reports/{report_id}/review` — 标记已审（只有 `draft`，否则 409 `NOT_DRAFT`；正文为空 422 `EMPTY_CONTENT`） |
| POST | `.../reports/{report_id}/publish` — 发布（须已审，否则 409 `NOT_REVIEWED`）：此刻生成 PPTX 并存档；同一周期之前发布的版本自动退回「已审」，客户手里同一周期只有一份。客户配置了推送渠道时，提交之后在后台推送（M5 第 6 批），结果见详情的 `push` |
| POST | `.../reports/{report_id}/withdraw` — 撤回发布（只有 `published`，否则 409 `NOT_PUBLISHED`），回到「已审」。审阅、发布、撤回都写审计日志（`report_review` / `report_publish` / `report_withdraw`） |
| POST | `.../reports/{report_id}/regenerate` — 同一周期、同样的平台与标题重新起草：202 `{report_id, task_id}`，新版本；旧版本原样留着 |
| GET | `.../reports/{report_id}/download?format=pptx` — PPTX 文件字节（经鉴权直接返回，不给签名链接：本地存储的签名链接是 `file://`，与 logo 同一个原因）。算一次导出（G-05：owner 不限，其余每个业务日有上限，超限 429 `EXPORT_LIMIT`）。已发布的给存档的那一份，其余按当前稿现生成；文件名只用 ASCII `report-YYYYMMDD-vN.pptx`；还没起草完成 409 `NOT_READY`。PDF 由预览页的浏览器打印另存（《开发执行方案》§6 M5 口径 1） |
| POST | `.../reports/{report_id}/send` — 重新推送到客户的企业微信 / 飞书 / 邮件（M5 第 6 批已实现，只给 owner）：202 `{queued: true}`，在后台推；未发布 409 `NOT_PUBLISHED`，客户没配渠道 409 `NO_CHANNEL`。推送内容只有交付品牌、标题、周期、「本期结论」前几条与客户视图登录链接（`PUBLIC_BASE_URL` + `/c/login?next=/reports/{id}`），不带附件、不发免登录链接。详情里的 `push: {channels_configured, pushed_at, result}`：`result` 是最近一次各渠道的 `{ok, status, errcode, errmsg, error}` 与推送时间 `at`，`pushed_at` 只在至少一个渠道成功时更新；每次推送写审计 `report_push`（只记各渠道成败） |

---

## 8. 系统管理（仅 owner）

| 模块 | 端点 |
|---|---|
| 客户与套餐 | `GET/POST /api/system/workspaces`<br>`GET/PATCH /api/system/workspaces/{ws_id}`<br>`POST /api/system/workspaces/{ws_id}/status`（状态机流转，非法流转 409 并给出可去的状态）<br>`GET /api/system/workspaces/expiring?days=30`（到期提醒；M2 先进总览待办；M5 已实现，H-03：试用 / 正式中、服务期在 N 天内到期或已过期的客户，返回与客户详情相同的结构，最早到期的在前；`days` 0 – 365）<br>`GET /api/system/workspaces/retention`（M6 第 2 批已实现，H-04：已终止、数据还没删的客户，返回与客户详情相同的结构外加 `latest_export: {id, status, created_at, downloaded} \| null`，截止日早的在前）。客户详情与列表（M6）补 `terminated_at`、`retain_until`（保留期截止日 = 终止时间的北京日期 + `data_retain_days`；没终止或数据已删除为 null）、`retain_days_left`（负数 = 已过）、`data_deleted_at`<br>交付与白标（M5 第 4 批已实现，G-07，每个写操作都返回整页 `{brand: {name, has_logo}, neutral_name, overrides: [{workspace_id, workspace_name, display_name, has_logo, report_cycle, wecom, feishu, feishu_signed, push_emails}]}`）：`GET /api/system/delivery`；`PUT /api/system/delivery-brand {name}`（空串 = 不设置）；`POST` · `DELETE /api/system/delivery-brand/logo`；`PUT /api/system/workspaces/{ws_id}/delivery {display_name}`（null 或空串 = 沿用全局）；`POST` · `DELETE /api/system/workspaces/{ws_id}/delivery/logo`；`GET /api/system/delivery/logo?ws_id=` 读图片字节（不传 = 全局）。logo 只收 jpg / png / webp、≤ 1 MB，按文件头判断，否则 422 `BAD_IMAGE` / `IMAGE_TOO_LARGE`。报告周期与客户推送渠道（M5 第 6 批，G-06）：`PUT /api/system/workspaces/{ws_id}/delivery/push {report_cycle?: off|weekly|monthly, push_emails?, wecom_webhook?, feishu_webhook?, feishu_secret?}`——地址与密钥不传 = 不改、空串 = 清掉，加密后存，**只写不读**（返回里只有 `wecom` / `feishu` / `feishu_signed` 是否已配置）；地址只收 `https://qyapi.weixin.qq.com/`、`https://open.feishu.cn/`、`https://open.larksuite.com/` 开头的，否则 422 `BAD_WEBHOOK`；邮箱最多 10 个，格式不对 422 `BAD_EMAIL`。`POST /api/system/workspaces/{ws_id}/delivery/push-test` 往已配置的渠道各发一条测试消息，返回 `{渠道: {ok, status, errcode, errmsg, error, recipients}}`（没配置任何渠道时 `none`），写审计<br>（M2 已实现前三项。路径参数叫 `ws_id`：`workspace_id` 是 `/api/admin` 下按客户作用域的约定，越权测试按它枚举） |
| 用户与权限 | M5 第 1 批已实现以下全部，均写审计日志（`permission_change`）：<br>`GET /api/system/users?type=internal\|client`（M5，H-05：返回 `[{id, email, display_name, user_type, is_active, mfa_enabled, locked, last_login_at, created_at, active_sessions, roles: [{id, role, workspace_id, workspace_name}]}]`；内部 / 客户分栏，带角色、客户、最近登录、是否停用）<br>`PATCH /api/system/users/{user_id}`（M5：`{display_name?, is_active?}`，返回同上的单个账号；停用即强制下线；不能停用自己，409 `SELF_DISABLE`——发起操作的 owner 始终可用，系统里就总留着一个 owner）<br>`POST /api/system/users/{user_id}/roles`（M5：`{workspace_id, role: operator\|reviewer}`，201 返回账号；客户账号 409 `USER_TYPE_MISMATCH`，owner 409 `ALREADY_OWNER`，重复 409 `ROLE_EXISTS`）、`DELETE /api/system/users/{user_id}/roles/{role_id}`（M5：撤销 operator / reviewer 或解除客户账号的绑定，返回账号；owner 409 `OWNER_ROLE`。客户账号不能直接改绑，解除后重新邀请）<br>`POST /api/system/users/{user_id}/sessions/revoke`（强制下线，M0 已实现）<br>`GET/POST /api/system/invitations`、`DELETE /api/system/invitations/{invitation_id}`（M5：`GET` 返回还没接受、没撤销、没过期的邀请 `[{id, email, role, workspace_id, workspace_name, invited_by, created_at, expires_at}]`；`POST {email, role, workspace_id}` 返回 `{token, expires_at}`，token 只出现这一次，前端拼成 `/invite?token=…`；同一邮箱、角色、客户的旧邀请自动作废；邀请与接受时校验账号类型，内部邮箱收客户邀请或反过来 409 `USER_TYPE_MISMATCH`，客户账号已绑定别的客户 409 `CLIENT_ALREADY_BOUND`，客户不存在 404；`DELETE` 204，已接受的 409 `INVITATION_ACCEPTED`） |
| 成本与配额 | `GET /api/system/cost/summary?month=YYYY-MM`（M3 已实现：按客户拆分监测与大模型成本，当月按已过天数外推到月底，对比月服务费给出 `loss` / `thin` / `ok` / `no_fee`，比值以「预计成本/服务费」两个金额给出）<br>`GET /api/system/cost/records`<br>`GET /api/system/balance`<br>`GET /api/system/reconciliation` |
| 数据源 | `GET /api/system/providers`（M3：当前 Provider、能力矩阵、近 7 日成功率、限流）<br>`POST /api/system/providers/measure-price` **★ 单价实测**（M3，异步）<br>`GET/PUT /api/system/price-table`（M3）<br>`GET/POST /api/system/metric-breaks`、`DELETE /api/system/metric-breaks/{break_date}`（M3：手工登记口径变更，趋势图标断层，D-07 / H-12；同一天只能登记一条）<br>（M3 已实现以上全部；单价实测返回 `task_id`，结果在异步任务的 `result.measured` 里） |
| Prompt 与模型 | `GET/POST /api/system/prompts`（M4 已实现：`GET ?task_type=` 列表带启用状态、分流权重、绑定模型、改了什么，打回率 x/n 与平均修改量（文章生成，近 90 天跨全部客户，`reference_only` 表示样本少于 20）、近 30 天调用 / 失败 / 平均成本；`POST {task_type, content, note, provider?, model?}` 在线编辑即新建版本，版本号由服务端顺延、默认不启用，front matter 或变量不合法 422 `BAD_PROMPT`，绑定的模型没价 422 `MODEL_UNPRICED`）<br>`GET /api/system/prompts/{prompt_id}`（含全文）、`GET /api/system/prompts/compare?a=&b=`（同一任务两版的 unified diff）<br>`POST /api/system/prompts/{prompt_id}/activate`（`{ab_weight?, exclusive}`：同一任务可多版同时启用即 A/B；`exclusive=true` 只用这一版 = 回滚）· `/deactivate`（任务至少保留一个启用版本，否则 409 `LAST_ACTIVE`）<br>`GET /api/system/llm-routes` · `PUT /api/system/llm-routes/{task_type}`（M4 已实现，H-14：`{provider, model, fallback_provider?, fallback_model?, max_tokens?, temperature?, options: {effort?, web_search?: {max_uses}}}`，不认识的参数 400；模型须在单价表里有价，生产环境 provider 须已接入；只能改已有任务）<br>`GET/PUT /api/system/llm-prices`（M4：模型单价列表 / 新增或改价 `{provider, model, input, output, currency}`，每百万 token）<br>`GET /api/system/llm-usage`（M3：按任务 × 模型的调用、token、成本、失败数）。全部改动写审计日志 |
| 告警规则 | `GET/POST /api/system/alert-rules`、`PATCH/DELETE /api/system/alert-rules/{rule_id}`（M3 已实现：全局规则 + 按客户覆盖，同一客户同类型一条；阈值按规则类型严格校验，拼错的键也拒绝；全局规则只能停用不能删除，409。`GET` 同时返回各类型阈值字段的 JSON Schema 与可选渠道）<br>`GET /api/system/alert-logs?days=&level=&workspace_id=`（M3 已实现）<br>`POST /api/system/alert-rules/test`（M5 已实现：`{channel?: wecom\|feishu\|email}`，不传 = 全部已配置的渠道；按真实链路发一条测试消息，返回 `{渠道: {ok, status, errcode, errmsg, error, note}}`——企业微信、飞书出错时 HTTP 也是 200，`errcode` 才是结论；指定的渠道没配置 `error: "未配置"`；不写告警记录，写审计日志 `alert_test`；服务器上用 `python -m app.cli alert-test`）。`GET /api/system/alert-rules` 同时返回 `configured: {wecom, feishu, email}`（服务器 `.env` 里配了哪些）；告警记录的 `channel_result` 每个渠道同样带错误码，规则渠道都没配置时多一项 `fallback` |
| 任务与队列 | `GET /api/system/tasks`（M3：今日执行概况，按客户 × 平台）<br>`GET /api/system/tasks/failed`（M3）<br>`POST /api/system/tasks/{provider_task_id}/retry` **★**（M3）· `POST /api/system/tasks/retry-batch`<br>`POST /api/system/tasks/enqueue`（M3：某客户某层立即跑一次）<br>`GET /api/system/queue/stats`（M3）<br>`GET /api/system/tasks/pending-timeout` **★ 跨境回调丢失信号**（M3）<br>（M3 已实现以上全部。重试：已拿到供应商任务号的重新轮询拉取，没拿到的沿用原 ID 重提，返回 `repoll` / `resubmit` / `already_completed`；手动入队请求体 `{ws_id, brand_id?, tier, run_date?}`，照样过配额闸并写审计） |
| 人工校正 | `GET /api/system/corrections/queue?days=&size=&platforms=`（M3 已实现：跨客户随机抽检队列，每条带客户、品牌与高亮词，校正仍走品牌下的端点）<br>准确率趋势见 §5 `monitor/corrections/accuracy-trend` |
| 审计日志 | M5 第 6 批已实现（G-05，只读）：`GET /api/system/audit-logs?start=&end=&action=&email=&workspace_id=&page=&page_size=` → `{total, items: [{id, occurred_at, action, user_email, workspace_id, workspace_name, object_type, object_id, detail, ip}], actions}`（日期是北京时间的业务日，默认近 30 天，最多 366 天；`email` 包含即可；`actions` 是全部操作名，筛选下拉框用）<br>`GET /api/system/audit-logs/export?…同上的筛选` → CSV（UTF-8 带 BOM，最多 1 万行，超出 422 `TOO_MANY_ROWS`），本身算一次导出、写审计<br>导出限额：`GET/PUT /api/system/export-limits {operator, client}`（每个业务日的次数，0 – 10000；owner 不限；改动写审计） |
| 数据与运维 | `GET /api/system/partitions`（M4 已实现，H-16：各分区父表 `{table, latest, months_ahead, level, detail, partitions: [{name, month, rows, size_bytes, leaked, archived_rows}]}`，`archived_rows` 是 M6 `archive-partitions` 归档校验时的行数、没归档为 null；下个月分区没建或任一子分区对 geo_app 有权限为 `error`，只建到下个月为 `warn`）<br>`POST /api/system/partitions/create`（M4：`{months}`（1 – 12，默认 3），用迁移角色调用 `create_monthly_partitions()`，幂等、顺带收回子分区权限；旧分区的归档由计划任务 `archive-partitions` 做，删除按《运维手册》§5.3 手工操作，不做成按钮）<br>`GET /api/system/backups`（M4，H-17：最近 30 次备份与 12 次演练、连续失败次数、距上次成功的小时数（> 26 `warn`、> 50 `error`）、距上次成功演练的天数（> 35 `warn`））· `POST /api/system/backups/drills`（M4：`{status, file_name?, started_at?, finished_at?, rows_checked, privileges_ok, note}`，时间必须带时区、不能晚于现在）<br>`GET /api/system/health`（M3 已实现：磁盘、内存、数据库、Redis 与队列、轮询与提交，每项 `ok` / `warn` / `error` + 说明；备份与计划任务由外部心跳服务盯，不在这里）<br>客户数据导出（M6 第 1 批已实现，H-20，《开发执行方案》§6 M6）：`POST /api/system/workspaces/{ws_id}/data-exports {include_screenshots: false}` 发起导出，202 返回一条导出记录（后台打包，进度经 `task_id` 查 `/api/admin/tasks/{task_id}`）；数据已删除 409 `DATA_DELETED`，已有一份在打包 409 `EXPORT_RUNNING`，客户不存在 404 · `GET /api/system/workspaces/{ws_id}/data-exports` 最近 20 条 `[{id, status: queued|running|succeeded|failed|expired, include_screenshots, size_bytes, sha256, summary: {brands, knowledge, questions, answers, sources, articles, reports, screenshots}, error, expires_at, download_count, last_downloaded_at, created_by, created_at, finished_at, task_id}]`（打包任务被清扫时显示为 `failed`）· `GET /api/system/workspaces/{ws_id}/data-exports/{export_id}/download` 经鉴权流式返回 ZIP（`application/zip`，文件名 `data-export-{客户}-{YYYYMMDD}-{id}.zip`），每次下载计数；过期 409 `EXPORT_EXPIRED`，还没打好 409 `EXPORT_NOT_READY`，导出记录不属于路径里的客户 404。发起与下载各写一次审计 `export`（kind `workspace_data` / `workspace_data_download`，owner 不限额）。客户数据删除（M6 第 3 批已实现，H-20，不可逆）：`GET /api/system/workspaces/{ws_id}/data-deletion` → `{workspace_name, status, data_deleted_at, retain_until, can_delete, blockers: [{code, message}], counts: {表名: 行数}, latest_downloaded_export: {id, created_at, last_downloaded_at} \| null, kept, backup_note, last_job: {task_id, status, error, result, created_at, finished_at} \| null}`（`counts` 只列不为 0 的租户表，`last_job.result` 是 `{tables, rows, files, accounts, kept}`）· `POST /api/system/workspaces/{ws_id}/data-deletion {confirm_name, skip_export: false}` 202 返回同上的预览（删除任务在后台跑，进度经 `last_job.task_id` 查）。不是已终止 409 `NOT_TERMINATED`；`confirm_name` 与客户名不一致（首尾空格不计）422 `CONFIRM_MISMATCH`；没下载过导出包且 `skip_export` 不是 true 409 `EXPORT_REQUIRED`；该客户还有在排队或运行的后台任务 409 `JOB_RUNNING`；已在删 409 `DELETION_RUNNING`；已删 409 `DATA_DELETED`。删除结束前做零残留扫描，不通过任务失败（`last_job.error` 列出残留）、客户仍是已终止，可重新发起。数据删除后：该客户的 `/api/admin/workspaces/{workspace_id}/*` 一律 404，`PATCH /api/system/workspaces/{ws_id}` 与导出 409 `DATA_DELETED`；状态接口不再允许「已终止 → 已归档」<br>`GET/PUT /api/system/settings`<br>`GET/POST /api/system/dicts/platforms`、`PATCH /api/system/dicts/platforms/{code}`，`GET/PUT /api/system/dicts/regions`、`GET/PUT /api/system/dicts/industries`（M3 已实现，H-19；地域与行业整体覆盖保存，存 `system_setting`） |

---

## 9. 客户只读端

**独立实现，不复用管理端接口。** workspace 从当前用户绑定关系推导，**不接受路径参数**（避免越权探测）。M5 实现：品牌用查询参数 `brand_id`（必填，在本客户内校验，读不到 404）；返回模型全部定义在 `app/api/client/` 里、统一 `Client` 前缀，不 import 管理端的任何 schema。

M5 第 3 批实现了除报告外的全部接口，第 5 批补上报告。只给客户账号：内部账号 403；账号没绑定客户 403 `CLIENT_UNBOUND`；客户已终止或已归档 403 `SERVICE_ENDED`。窗口一律截止到该品牌最近有数据的一天，参数只有 `days`；比率都是 `{value, x, n}`，环比带 `{previous, change_pp, significant, direction, reason}`（与管理端同口径，《技术方案》§9）。对照组只以聚合基线出现，问答明细里没有对照组问题。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/client/me` | 当前账号、客户名、可看的品牌、交付品牌：`{email, display_name, customer_name, brands: [{id, name}], delivery: {name, has_logo}}`（M5；`delivery.name` 是客户覆盖 → 全局 → 中性名称） |
| GET | `/api/client/logo` | 交付品牌的 logo 图片字节（客户覆盖优先，其次全局）；没有 logo 404（M5） |
| GET | `/api/client/overview?brand_id=` | 提及率、排名、情感、趋势：近 7 天对比前 7 天（提及率、Top3、负面率、平均排名、情感）、有数据的平台数与问题数、近 30 天每日与 7 日滚动的趋势点、断层日期 |
| GET | `/api/client/monitor/dashboard?brand_id=&days=7` | 指标看板：`answers`（有效回答数）、`incomplete`、五个比率的环比、平均排名、情感、`by_platform`、`control_baseline`。**不给**层级拆分、计划次数、告警阈值 |
| GET | `/api/client/monitor/answers?brand_id=&days=7&platform=&question_id=&mentioned=&quadrant=&page=&page_size=` | 问答明细：每条 `{id, run_date, question, platform_code, platform_name, mention_position, sentiment, quadrant, references, own_references, own_cited, has_screenshot}`，另附窗口内有回答的问题 `questions` 供筛选。不含检索词、原始响应、判定来源与校正记录 |
| GET | `/api/client/monitor/answers/{answer_id}?brand_id=` | 单条详情：回答原文、本品提及与情感、提及语境、四象限、高亮词、信源（三色 `owner` 与是否被引用）、品牌排名、截图 10 分钟签名链接。不含推理过程、检索词、推荐追问、分享链接、内部 id；对照组问题的回答 404 |
| GET | `/api/client/monitor/trends?brand_id=&days=30` | 趋势：四种指标的日值与 7 日滚动值；`breaks: [{run_date, label}]` 只说「数据口径调整」，不给数据来源、版本与登记说明 |
| GET | `/api/client/monitor/competitors?brand_id=&days=30` | 竞品排名：`board`（上榜率 x/n、平均名次、Top1 / Top3、排在本品前面的次数）、`by_platform`、`praise` / `criticism`（AI 回答里评价本品的正负面词，带上一窗口计数与上下文）。不带一键转内容任务与问题 id |
| GET | `/api/client/tracking/articles?brand_id=&days=30` | 自己的文章效果：只含已发布的文章（`article_url`），`{title, url, platform_type, published_at, referenced, cited, cited_with_mention, citation_rate, days_to_referenced, days_to_cited, days_to_mention, daily_cited}`；不区分系统内发布还是外部登记 |
| GET | `/api/client/reports?brand_id=` | 已发布的复盘报告：`items: [{id, title, period_start, period_end, published_at, data_as_of}]`，按周期倒序（M5） |
| GET | `/api/client/reports/{report_id}?brand_id=` | 报告详情：上面的字段 + `content_md`（终稿）+ `view`（图表与数据表：周期与上期、平台、核心指标与环比、按平台拆分、对照组基线、竞品前 5、每日与 7 日滚动的提及率、口径调整日期、本期发布的内容、发文前后效果、被引用的内容）。**不给**模型初稿、下期计划素材、模型输入、校验结果、模型与 prompt 版本、审阅人；未发布的、别的品牌的 404（M5） |
| GET | `/api/client/reports/{report_id}/download?brand_id=` | 发布时存档的 PPTX 文件字节（M5）；算一次导出：客户账号每个业务日默认 20 次，超限 429 `EXPORT_LIMIT`，写审计 |

**绝不暴露**：成本、单价、配额、Provider 信息、系统配置、未发布文章、任何其他客户的数据。检索词图谱默认不开放（商业决策）。

**导出限流**：每用户每日导出次数上限，全部记审计日志（M5 第 6 批已实现，G-05：owner 不限，运营 / 审核员 50、客户 20 次每业务日，`system_setting.export_limits` 可改；超限 429 `EXPORT_LIMIT`）。算导出的只有服务端产出的文件：报告 PPTX（管理端与客户端）、文章 Word（`.../articles/{id}/export?format=docx`；复制用的 Markdown / 纯文本 / 公众号 HTML 不算）、审计日志 CSV。计数就是审计日志里当天的 `export` 条数，检查与记录在同一个事务里、按账号加锁。

**零泄露（G-04）**由三道测试保证：响应字段名对照禁用词表、金丝雀字符串遍历全部客户端端点、客户账号遍历全部管理端路由（《开发执行方案》§6 M5）。

---

## 10. 外部回调

```
POST /hook/mlzs/{secret}
```

- **密钥校验**：路径含 32 位随机串（或验签），校验失败返回 404
- **幂等**：同 `taskId` 重复回调不重复处理
- **快速返回**：收到即标记 + 入队，**立即返回 200**，绝不同步拉结果
- **限流**：Nginx `limit_req` 兜底
- **密钥不进日志**：Nginx、uvicorn 访问日志与 Sentry 都不得记录该路径的完整 URL（《部署与运维方案》§10）

> 跨境回调可能丢失，**系统正确性依赖 3 分钟轮询，回调只是加速**。

---

## 11. 异步任务约定

耗时操作统一返回 `task_id`，前端轮询或走 SSE：

```
POST .../articles/generate   → 202 {"task_id": "..."}
GET  /api/admin/tasks/{task_id} → {"status":"queued|running|succeeded|failed|cancelled","result":{...},"progress":0.6}
```

适用：文章生成、报告生成、语义扩展、客户方向分析、单价实测、导出、手动补跑、失败任务重试。

- **状态存在 `async_job` 表**（《数据库设计》⑧），`task_id` 是它的 `public_id`（UUID），不暴露自增 id
- 查询走作用域 session：只能查到自己有权限的 workspace 下的任务；系统级任务（如单价实测）仅 owner 可见
- `result` 只放引用（如 `article_id`、导出文件的签名 URL），不放大块内容
- Worker 崩溃导致任务卡在 `running`：运行中定期刷新 `heartbeat_at`，超过 5 分钟未刷新由清扫任务标为 `failed`，前端不会无限转圈

---

*2026-09-09 · 配套《数据库设计》《开发执行方案》《管理端功能设计》*