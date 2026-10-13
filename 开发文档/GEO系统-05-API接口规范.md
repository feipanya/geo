# GEO 系统 · API 接口规范

> FastAPI 实现，运行时以自动生成的 OpenAPI 为准；本文档定义**约定与端点清单**，用于开发前的范围确认。
> 前端类型用 `openapi-typescript` 从 OpenAPI 生成，避免手写字段对不上。
> 更新于 2026-10-10（文件签名 URL；MFA 恢复码；异步任务落表；回调日志要求）。
> 更新于 2026-10-13（M2 已实现的端点按实际路径修正，标「M2」；与原清单不同的地方逐条说明）。

---

## 1. 通用约定

### 1.1 命名空间

| 前缀 | 用途 | 访问角色 |
|---|---|---|
| `/api/auth/*` | 认证 | 公开 / 已登录 |
| `/api/admin/*` | 管理端业务 | owner / operator / reviewer |
| `/api/system/*` | 系统管理 | **仅 owner** |
| `/api/client/*` | 客户只读 | client |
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
| POST | `/api/auth/login` | 邮箱 + 密码 +（MFA 码 **或** 一次性恢复码） |
| POST | `/api/auth/refresh` | 刷新 access token |
| POST | `/api/auth/logout` | 吊销当前会话 |
| GET | `/api/auth/me` | 当前用户、角色、可访问 workspace 列表 |
| POST | `/api/auth/invitation/accept` | 凭邀请 token 设置密码 |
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
| GET | `/api/admin/workspaces/{ws}/overview` | 单客户概览 + 七步引导完成状态（M3） |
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
| POST | `.../brands/{id}/competitors/{cid}/confirm` — 确认自动发现的竞品 |
| GET/POST/DELETE | `.../brands/{id}/owned-domains` — ★ 自有域名清单 |
| GET/PUT | `.../brands/{id}/guideline` — 品牌口径与禁用语 |
| GET/POST/DELETE | `.../brands/{id}/kb-documents` |

### 客户方向分析

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `.../brands/{id}/direction/analyze` | 触发分析（异步，返回 task_id） |
| GET | `.../brands/{id}/direction` | 客群分类、应用场景、业务方向 |
| POST | `.../brands/{id}/direction/to-keywords` | 一键转核心词 |

### 词库

| 方法 | 路径 |
|---|---|
| GET/POST/PATCH/DELETE | `.../brands/{id}/keywords` |
| POST | `.../brands/{id}/keywords/{kid}/expand` — 语义扩展（异步） |
| GET/POST/PATCH/DELETE | `.../brands/{id}/questions` |
| POST | `.../questions/batch-tier` — 批量改 tier |
| POST | `.../questions/dedupe` — 相似度去重建议 |
| GET | `.../brands/{id}/question-candidates` — ★ recommendedQuestions 候选池 |
| POST | `.../question-candidates/{cid}/adopt` · `/reject` |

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
| GET | `.../monitor/competitors` | 竞品排名 + 正负面关键词标签 |
| GET | `.../monitor/sources` | 信源分析 |
| GET | `.../monitor/videos` | 视频统计 + 结论式提示 |
| POST | `.../brands/{id}/monitor/answers/{answer_id}/correct` | 人工校正（M2）：`{field, value, note}`；提交与原判定相同的值 = 确认无误，计入准确率 |

> 人工校正原计划放在 `/api/system/corrections/*`（仅 owner）。实现时改到品牌下（2026-10-13 确认）：reviewer、operator 也有校正权限（`correct_answer`），按客户作用域走 RLS 更稳妥。跨客户的校正队列等有需要再加。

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
| GET | `.../operation/daily?run_date=` | 问题列表 + 环比 + 状态标记 |
| GET | `.../operation/daily/{question_id}` | 展开详情：摘要 / 竞品归因 / 建议 / 证据链 |
| POST | `.../operation/suggestions/{sid}/act` | **一键执行建议** → 创建文章任务 |
| POST | `.../operation/negative-keywords/{kw}/to-article` | **★ 负面词一键转内容任务** |

**`daily/{question_id}` 响应**：

```json
{
  "summary": "昨日 3 平台检测 9 次，提及 6 次，平均排名 2.3。近 7 日提及 39/63（61.9%），前 7 日 45/63（71.4%），变化在波动范围内…",
  "competitor_reason": "竞品 A 被推荐主因是被引用了 3 篇对比评测…",
  "gap_analysis": "本品在豆包平台无任何信源覆盖",
  "suggestions": [
    {"id":1,"type":"cited_no_brand","text":"强化品牌与观点绑定",
     "action":"generate_rewrite","payload":{"article_id":123}}
  ],
  "evidence": {"screenshot_url":"…","share_url":"…","answer_id":456,
               "detected_at":"…","model":"doubao"}
}
```

---

## 6. 管理端 · 内容闭环

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `.../brands/{id}/search-keywords/graph` | **★ 检索词图谱**（M2）：词频排行 + 同一问题在各平台的改写词 |
| GET | `.../brands/{id}/search-keywords/gaps` | **★ 内容缺口**（M2）：高频但信源里从没出现过我的内容、也没有文章以它为目标的检索词 |
| POST | `.../search-keywords/{kw}/to-article` | 缺口一键建选题（M4，随文章生成上线） |
| GET | `.../brands/{id}/tracking/articles` | 作品引用追踪列表（M2）：被搜到 / 被引用 / 被引率 / 收录滞后期 / 每日被引 |
| POST | `.../brands/{id}/tracking/articles` | **外部已发布文章登记**（F-18，M2）：URL、标题、发布时间（必须带时区）、目标问题 |
| GET/PATCH/DELETE | `.../brands/{id}/tracking/articles/{article_url_id}` | 详情（引用趋势、按平台、目标问题上的四象限、滞后期、最近引用）/ 改标题等 / 取消追踪（M2） |
| GET | `.../brands/{id}/tracking/quadrants` | 四象限汇总（M2）：整体 / 按平台 / 按问题 |
| GET | `.../tracking/platform-weights` | **★ 信源平台权重表** |
| GET | `.../tracking/before-after/{article_url_id}` | 效果归因（含对照组基线） |
| POST | `.../articles/generate` | 生成文章（异步） |
| GET/PATCH | `.../articles/{id}` | |
| POST | `.../articles/{id}/submit-review` | 提交审核 |
| POST | `.../articles/{id}/approve` · `/reject` | 审核（reject 必须带 `reject_category`） |
| GET | `.../articles/{id}/revisions` | 修改留痕 |
| GET | `.../articles/review-stats` | **打回原因分布 → prompt 迭代依据** |
| GET/POST | `.../publish-accounts` | 发布账号与节奏限流配置 |
| GET/POST | `.../publish-plans` | 排期（创建时校验节奏限流） |
| POST | `.../publish-plans/{id}/cancel` | |
| GET | `.../articles` | 文章库（支持按效果排序） |

---

## 7. 管理端 · 报告

| 方法 | 路径 |
|---|---|
| GET/POST | `.../reports` — 创建复盘报告（异步） |
| GET | `.../reports/{id}` — 在线预览 |
| GET | `.../reports/{id}/download` — PPT/PDF |
| POST | `.../reports/{id}/send` — 推送企微/飞书/邮件 |

---

## 8. 系统管理（仅 owner）

| 模块 | 端点 |
|---|---|
| 客户与套餐 | `GET/POST /api/system/workspaces`<br>`GET/PATCH /api/system/workspaces/{ws_id}`<br>`POST /api/system/workspaces/{ws_id}/status`（状态机流转，非法流转 409 并给出可去的状态）<br>`GET /api/system/workspaces/expiring`（到期提醒；M2 先进总览待办）<br>（M2 已实现前三项。路径参数叫 `ws_id`：`workspace_id` 是 `/api/admin` 下按客户作用域的约定，越权测试按它枚举） |
| 用户与权限 | `GET/POST /api/system/users`<br>`PATCH /api/system/users/{id}`<br>`POST /api/system/users/{id}/roles`<br>`POST /api/system/users/{id}/sessions/revoke`（强制下线）<br>`POST /api/system/invitations` |
| 成本与配额 | `GET /api/system/cost/summary`（按客户拆分 + **服务费占比**）<br>`GET /api/system/cost/records`<br>`GET /api/system/balance`<br>`GET /api/system/reconciliation` |
| 数据源 | `GET/PATCH /api/system/providers`<br>`POST /api/system/providers/{p}/measure-price` **★ 单价实测**<br>`GET/PUT /api/system/price-table` |
| Prompt 与模型 | `GET/POST /api/system/prompts`<br>`POST /api/system/prompts/{id}/activate`<br>`GET/PUT /api/system/llm-routes`<br>`GET /api/system/llm-usage` |
| 告警规则 | `GET/POST/PATCH /api/system/alert-rules`<br>`GET /api/system/alert-logs` |
| 任务与队列 | `GET /api/system/tasks`（今日执行概况）<br>`GET /api/system/tasks/failed`<br>`POST /api/system/tasks/{id}/retry` **★**<br>`GET /api/system/queue/stats`<br>`GET /api/system/tasks/pending-timeout` **★ 跨境回调丢失信号** |
| 人工校正 | `GET /api/system/corrections/queue`<br>`POST /api/system/corrections`<br>`GET /api/system/corrections/accuracy`（准确率趋势） |
| 审计日志 | `GET /api/system/audit-logs`（按用户/客户/时间/操作搜索）<br>`GET /api/system/audit-logs/export` |
| 数据与运维 | `GET /api/system/partitions`<br>`POST /api/system/partitions/create`<br>`GET /api/system/backups`<br>`GET /api/system/health`<br>`GET/PUT /api/system/settings`<br>`GET /api/system/dicts/{platform\|region}` |

---

## 9. 客户只读端

**独立实现，不复用管理端接口。** workspace 从当前用户绑定关系推导，**不接受路径参数**（避免越权探测）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/client/overview` | 提及率、排名、情感、趋势 |
| GET | `/api/client/monitor/dashboard` | 指标看板 |
| GET | `/api/client/monitor/answers` | 问答明细 + 证据链 |
| GET | `/api/client/monitor/trends` | 趋势 |
| GET | `/api/client/monitor/competitors` | 竞品排名 |
| GET | `/api/client/tracking/articles` | 自己的文章效果 |
| GET | `/api/client/reports` · `/{id}/download` | 复盘报告 |

**绝不暴露**：成本、单价、配额、Provider 信息、系统配置、未发布文章、任何其他客户的数据。检索词图谱默认不开放（商业决策）。

**导出限流**：每用户每日导出次数上限，全部记审计日志。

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