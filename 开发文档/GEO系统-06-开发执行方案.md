# GEO 系统 · 开发执行方案

> 天天翻的那份：代码怎么组织、哪些坑别踩、检测 API 和大模型怎么接、按什么节奏推进。
> 配套：《技术方案》《数据库设计》《API 接口规范》《Prompt 设计规范》《部署与运维方案》《功能需求清单》
> ⚠️ **本文于 2026-10-10 依据其余 9 份文档重建**（原稿未进仓库）。凡标「建议」的是新提出、尚未拍板的做法；标「待核对」的要等接入真实 API 后确认。若手上有原稿，以原稿为准合并。
> 更新于 2026-10-10（第二轮：引用写入规则、异步任务、MFA 引导与恢复、指标计算、新增踩坑项、MVP 里程碑）。
> 更新于 2026-10-12（M1 代码完成：§1.1 按实际结构修正、§2 新增 M1 踩坑、§3.3 / §3.6 按实现修正、§6 M1 清单、§8 待办）。
> 更新于 2026-10-13（M2 代码完成：§1.1 补前端与新模块、§2 新增 M2 踩坑、§5 前端检查、§6 M2 清单、§8 待办）。
> 更新于 2026-10-13（M3 开工：§4.1 大模型选型、密钥与默认路由落定，§4.2 补 `answer_fill`、归因按问题合并各平台，§6 M3 拆分与三个口径）。
> 更新于 2026-10-15（M4 开工：§4.1 M4 默认路由、联网搜索、embedding 与按 prompt 版本绑定模型，§4.2 语义扩展与分类改写候选池，§4.3 embedding 定案，§6 M4 拆分、六个口径与清单）。

---

## 1. 代码架构

### 1.1 仓库结构

```
geo/
├── app/
│   ├── main.py                  # FastAPI 入口
│   ├── config.py                # pydantic-settings；启动时校验必需密钥，缺失直接退出（A-14）
│   ├── cli.py                   # python -m app.cli --help 列全部命令；crontab 打印计划任务、preflight 上线前自检（M7）
│   ├── api/
│   │   ├── deps.py              # get_current_user / get_scoped_session
│   │   ├── auth/                # /api/auth/*
│   │   ├── admin/               # /api/admin/*，按《API 接口规范》§3–7 分模块
│   │   ├── system/              # /api/system/*，仅 owner
│   │   ├── client/              # /api/client/*，独立实现，不 import admin 的任何 schema
│   │   └── hook.py              # /hook/mlzs/{secret}
│   ├── db/
│   │   ├── session.py           # engine、连接池、租户上下文注入（§1.3）
│   │   └── models/              # SQLAlchemy 模型，按《数据库设计》8 个领域分文件
│   ├── providers/               # ★ 检测数据源适配层（§3）
│   │   ├── base.py              # GeoProvider / NormalizedAnswer / ProviderCapabilities
│   │   ├── molizhishu/          # client.py（HTTP）+ mapper.py（字段映射）——待接入（§8）
│   │   └── mock.py              # 确定性模拟 + 故障注入；录制回放待真实接入后补（§3.7）
│   ├── llm/                     # ★ 大模型网关（§4）
│   │   ├── gateway.py           # 路由、重试、降级、记账
│   │   ├── prompts.py           # Prompt 加载与变量渲染
│   │   ├── adapters/            # claude（官方 SDK）/ openai_compat / mock（开发与 CI，可脚本化注入故障与输出）
│   │   └── schemas/             # 各分析类任务的输出 Schema
│   ├── prompts/v{n}/*.md        # Prompt 基线文件（进版本库；在线编辑出的版本用 export-prompts 导回，见 §4.4）
│   ├── services/                # 业务逻辑：monitoring/（规则、切批、入队、提交、轮询、入库、能力降级补算、截图、回调）
│   │                            #   / cost / finance（余额、对账、单价实测）/ alerts / metrics（§9 指标口径的唯一实现）
│   │                            #   / analysis（四象限、检索词、作品引用）/ overview（跨客户总览）/ workspaces
│   │                            #   / operation（运营中心规则摘要与建议、内容任务）/ attribution（归因预生成）
│   │                            #   / competition / media / effect / candidates / rewrites（改写模式）/ corrections
│   │                            #   / llm_admin / ops（任务与队列）/ alert_admin / system_admin / health
│   │                            #   / knowledge/（M4：抽取、切分、入库与嵌入、RAG 检索）/ lexicon（方向分析、扩展、去重、分类）
│   │                            #   / articles/（M4：generation 生成与上下文、markdown 解析与导出、editing 修改量、checks 审核前检测）
│   │                            #   / publishing（排期、节奏限流、到期提醒）/ maintenance（分区、备份与恢复演练）/ jobs（异步任务）
│   │                            #   / users（M5：用户与权限）/ delivery（M5：交付品牌、白标与客户推送渠道）
│   │                            #   / reports · report_pptx · report_push（M5：复盘报告的快照与起草、PPTX、推送）/ exports（M5：导出限流）
│   │                            #   / data_export · data_purge（M6：客户数据导出与删除）/ partition_archive（M6：旧分区归档）
│   │                            #   / preflight（M7：上线前自检，不打印任何密钥）
│   ├── tasks/                   # Celery 任务：薄壳，只调 services
│   └── core/                    # money / timeutil / urlnorm / logging / errors / ratelimit（令牌桶）
│                                #   / storage（OSS 走 S3 兼容接口，开发用本地目录；M6 起有列举、删除、流式读写与按客户的前缀约定）/ heartbeat / locks（跨进程互斥）
│                                #   / safe_fetch（抓取用户填的网址，防 SSRF）/ mailer（M5：发邮件，标准库 smtplib）/ images（按文件头判断图片类型）
│                                #   / schedule（M7：计划任务清单的唯一来源，与《部署与运维方案》§8 / §13.1 由测试核对）
├── migrations/                  # Alembic，按《数据库设计》§8 编号
│   ├── sql/                     # 每个迁移的 up / down SQL；DDL 块与《数据库设计》逐字一致
│   └── versions/                # 001–017，只负责执行对应 SQL 文件
├── scripts/
│   ├── check_privileges.sql     # 《数据库设计》§5.1 权限自检
│   ├── check_doc_sql_sync.py    # 迁移 SQL 与《数据库设计》一致性检查（CI）
│   ├── check_doc_prompt_sync.py # prompt 基线与《Prompt 设计规范》一致性检查（CI）
│   ├── check_code_rules.py      # 架构纪律静态检查（CI）
│   ├── check_client_bundle.py   # 客户入口构建产物扫描：能加载到的文件里没有系统名与管理端接口路径（CI，M5）
│   ├── check_constraints.py     # 依赖锁定一致、服务器（aarch64）都有预编译 wheel；--update 重新生成锁定（CI，M7）
│   ├── export_openapi.py        # 导出 OpenAPI 给前端生成类型（CI 校验生成物是否最新）
│   ├── seed_demo.py             # 本地联调的演示数据（两个客户、三周 Mock 数据，走真实管道；生产拒绝执行）
│   ├── idor_test.py             # 部署前钩子：权限自检 + 越权测试（A-10）
│   ├── backup.sh                # 每日加密备份 + 上传（A-13）
│   ├── init_env.py              # 首次部署生成 .env：密钥与三个连接串，只填空的、不显示值（只用标准库，M7）
│   ├── bench_gevent_db.py       # gevent + 数据库驱动协作性压测（I-03）
│   └── bench_volume.py          # 数据量压测：geo_bench 库里造 15 客户 × 12 个月，量各页接口（I-01，M7）
├── deploy/
│   ├── docker-compose.yml       # 服务器上的 PostgreSQL
│   ├── deploy.sh                # 部署新版本：检查、备份、越权测试（临时容器）、构建、迁移、上线；迁移前失败即退回（M7）
│   ├── nginx-site.conf          # 宝塔站点配置里要粘的两段（与《部署与运维方案》§10 由测试核对，M7）
│   └── supervisor/geo.conf      # API 与 Worker 的进程守护，复制到 /etc/supervisor/conf.d/（M7）
├── tests/
│   ├── fixtures/molizhishu/     # 录制的真实响应（脱敏）
│   ├── unit/
│   ├── integration/             # 真实 PostgreSQL，应用以 geo_app 身份连接
│   └── security/                # 越权测试：从 OpenAPI 自动枚举全部路由；客户视图零泄露（M5）
├── web/                         # Vue 3 + Vite + TypeScript SPA（构建产物 dist/ 由 Nginx 托管）
│   ├── index.html · client.html # 两个入口：管理端 / 客户视图（M5，/c/...，包里不含管理端代码与系统名）
│   ├── openapi.json             # 后端接口快照；src/api/schema.d.ts 由它生成，不手写字段
│   └── src/                     # api/（带自动续期的客户端）· lib/（登录态、加载态、北京时间输入、文件与复制、发布平台与任务名、首屏预取页面代码）
│                                #   · components/（图表、状态、检测报告、diff）· views/ · client/（客户视图，只调 /api/client）
├── requirements.txt             # 直接依赖；开头的 -c constraints.txt 让 pip install -r 自动带上锁定
├── constraints.txt              # 全部依赖（含间接依赖）的精确版本，由 check_constraints.py --update 生成（M7）
└── .env.example                 # 列全部配置项，不含真值
```

### 1.2 分层规则

```
api ──▶ services ──▶ db / providers / llm / core
tasks ──▶ services
cli ──▶ services
```

- **反向依赖一律禁止**：providers、llm、core 不 import services；services 不 import api
- **模力指数的字段名只允许出现在 `app/providers/molizhishu/`**。CI 加一条 grep：`answerContent|referenceList|citationList|mentionPosition|searchKeywords` 在该目录外出现即失败（B-01 的可执行版本）
- **`app/api/client/` 不得 import `app/api/admin/`**，同样用 CI grep 卡住（《API 接口规范》§1.1：客户端接口独立实现）
- **客户账号进不了 `/api/admin`**（M5）：`main.py` 挂管理端路由时统一带 `require_internal` 依赖，先于端点自己的依赖执行；只靠功能点挡不住（客户角色带「查看监测数据」）。`tests/security/test_idor.py` 让客户账号遍历全部管理端与系统管理路由，必须全部 403
- **Celery 任务和 CLI 命令只做参数解析与调度**，逻辑在 services 里，便于单测和手动重跑共用一套代码

### 1.3 数据库会话与租户作用域

1. **endpoint 拿不到裸 session**。只能通过 `Depends(require(Perm.X))`（内部是 `workspace_access`，见 `app/api/deps.py`）：先校验当前用户对路径里 `workspace_id` 的角色（无权限返回 404），再开事务并注入租户上下文
2. **注入用 `set_config(..., true)`，不用拼 `SET LOCAL` 字符串**——`SET LOCAL` 不能带绑定参数，字符串拼接就是注入点。`true` 表示仅在当前事务内有效，效果等同 `SET LOCAL`：

   ```python
   @event.listens_for(Session, "after_begin")
   def _inject_tenant(session, transaction, connection):
       ctx = session.info.get("tenant")          # 由 get_scoped_session 写入
       if ctx is None:
           raise RuntimeError("未设置租户上下文的 session")   # 宁可报错，不可裸跑
       connection.execute(
           text("SELECT set_config('app.workspace_id', :ws, true), "
                "set_config('app.is_owner', :owner, true)"),
           {"ws": str(ctx.workspace_id or ""), "owner": "on" if ctx.is_owner else "off"},
       )
   ```

3. **跨租户的后台任务**（轮询全部待完成任务、对账、跨客户聚合统计等）使用显式的 `system_session()`（`is_owner = on`）。它只允许出现在 `app/tasks/`、`app/cli.py` 和 `app/services/` 的后台流程里，**`app/api/` 下出现即 CI 失败**
4. **连接预算与事务纪律**见《部署与运维方案》§3.1：调外部 API 期间不得持有事务
5. **用户提交的引用 id，写入前先读一遍**：如 `target_question_id`、`answer_id`，先在同一个作用域 session 里把被引用行读出来（读受 RLS 约束，读不到返回 404），再写入。复合外键（《数据库设计》§3.4）是数据库层兜底，应用层不能依赖它报错来做权限判断
6. **指标一律从 `answer_effective` 视图取**（校正值优先），计算口径与显著性判定集中在 `services/metrics.py`，按《技术方案》§9 实现；看板、运营中心、报告、告警共用，不各写一套

### 1.4 配置与密钥

- 全部配置走 `app/config.py`（pydantic-settings），从 `.env` 显式加载（宝塔 cron 环境变量不可靠）
- 两个数据库连接串：`DATABASE_URL`（`geo_app`，应用与 Worker 用）、`MIGRATION_DATABASE_URL`（迁移角色，仅 Alembic 与建分区任务用）
- `GEO_PROVIDER`：`mock` | `molizhishu`。**非生产环境默认 `mock`**，切到真实 Provider 必须显式配置，防止本地调试误花钱
- 启动时校验必需项非空，缺失立刻退出并打印缺了哪个（A-14）
- 安全相关配置：`MFA_ENCRYPTION_KEY`（加密 TOTP 密钥）、`BACKUP_AGE_RECIPIENT`（备份公钥，私钥不上服务器）、`HEARTBEAT_URL_*`（各计划任务的心跳地址）、截图桶与备份桶**各自独立**的 OSS 凭证

### 1.5 账号引导与 MFA 恢复

- **第一个 owner 怎么来**：邀请制要求已有 owner 发邀请，第一个账号无从产生。`python -m app.cli create-owner --email <邮箱>` 在服务器上生成一次性邀请链接打印到终端，接受后强制绑定 MFA。只在库里没有 owner 时可用
- **MFA 设备丢失**：恢复码登录（A-07），或服务器上 `python -m app.cli reset-mfa --email <邮箱>`（清除绑定与恢复码、吊销会话、写审计日志）。处置流程见《运维手册》§3.13
- TOTP 密钥用 `MFA_ENCRYPTION_KEY` 做应用层对称加密后存 `app_user.mfa_secret_enc`；恢复码只存哈希

### 1.6 异步任务

- 耗时操作（文章生成、报告、导出、单价实测、手动补跑、失败重试）一律先写 `async_job`，再投递 Celery，返回 `public_id` 作为 `task_id`
- 状态以 `async_job` 为准，Celery 配 `task_ignore_result=True`，不用结果后端
- 运行中每 30 秒刷新 `heartbeat_at`；清扫任务把超过 5 分钟未刷新的 `running` 标为 `failed`（Worker 崩溃、被重启时前端不会无限转圈）

### 1.7 日志

- 结构化 JSON 日志，`app.log`（API）/ `worker.log`（Worker）分开
- **每次外部调用记一行**：目标（provider / llm / oss）、接口、耗时 ms、状态、成本、`consumer_task_id` 或 `ref_id`（A-12）
- Sentry 接入 FastAPI 与 Celery；预期内的业务错误（配额触顶等）不上报 Sentry，只记日志
- **回调密钥不进任何日志**：uvicorn 关访问日志、`/hook/` 只记 `taskId`、Sentry `before_send` 脱敏 URL（《部署与运维方案》§10）
- **带凭据的地址不进日志**（M5）：`httpx` / `httpcore` 自己的 INFO 日志会打出完整请求地址，企业微信 webhook 的密钥在 `?key=` 里、飞书的在路径里、心跳地址带令牌。`configure_logging` 把这两个日志器压到 WARNING，对外调用只由 `log_external_call` 记不含地址的一行；告警推送结果里也不放地址

---

## 2. 踩坑清单

各文档里散落的坑集中在这里。写到相关代码时对照一遍。

### 时间与金额

| 坑 | 后果 | 做法 |
|---|---|---|
| 用 `date.today()` / 无时区 datetime | 服务器若回到 UTC，0–8 点的数据记到前一天 | 业务日期统一走 `core.timeutil.biz_date()`（按 Asia/Shanghai 计算）；CI grep 禁止 `date.today()` 与 `datetime.now()` 无参调用 |
| `resp.json()` 解析金额 | `0.18` 先变成二进制 float 再转 Decimal，对账出现 0.0000001 级误差 | 解析供应商响应用 `json.loads(resp.text, parse_float=Decimal)`；全链路 `Decimal`，对外输出为字符串（《API 接口规范》§1.6） |
| `DATE + INTERVAL` 当日期用 | 结果是 timestamp；传给按 DATE 定义的函数直接报错 | 显式 `::DATE`（已在建分区调用中踩到，见《数据库设计》§6） |

### 幂等与调度

| 坑 | 后果 | 做法 |
|---|---|---|
| `consumerTaskId` 不含 `brand_id` / 切批不确定 | 多品牌撞 ID 被静默丢弃；或重复入队切出不同批次导致重复提交 | 严格按《数据库设计》§4 的生成规则，单测覆盖 |
| 计划任务重叠执行 | 重复提交、重复扣费 | `flock -n` + 确定性 ID 两道防线（《部署与运维方案》§8） |
| 提交超时后直接重试 | 跨境超时 ≠ 失败，盲目重试重复扣费 | 先查后重试，见 §3.5 |
| 回调里同步拉结果 | 跨境链路下超时，供应商判定回调失败 | 回调只做：校验 → 标记 → 入队 → 立即 200 |
| 回调与轮询同时拉同一子任务 | 重复入库，提及率与成本双算 | 入库事务内 `FOR UPDATE` 锁子任务行 + `uq_answer_subtask` 唯一索引兜底，见 §3.3 |
| Redis 用 `allkeys-lru` | 高峰期静默吃掉排队中的任务 | DB 0 broker 用 `noeviction`，DB 1 缓存显式 TTL |
| 宝塔 cron 失败只写日志 | 入队脚本静默失败一周才发现 | CLI 入口统一 try/except → 推企微/飞书 |

### 数据库

| 坑 | 后果 | 做法 |
|---|---|---|
| `GRANT ... ON ALL TABLES` 写在 001 | 后建的表 geo_app 全部无权限 | `ALTER DEFAULT PRIVILEGES`（《数据库设计》§1） |
| geo_app 持有分区子表权限 | 直查子分区绕过 RLS、可删审计日志 | 只用 `create_monthly_partitions()` 建分区；部署前跑权限自检 |
| 忘建下月分区 | 当天所有写入失败 | 每月 25 日任务 + critical 告警 + 一次建 3 个月 |
| 外部调用期间持有事务 | 连接池耗尽，Worker 吞吐掉到个位数 | 短事务读 → 释放 → 调 API → 短事务写 |
| gevent 下驱动阻塞 | 一个慢查询卡住 100 个协程 | 已验证 psycopg 3.3 + gevent 是协作式的（100 协程 / 20 连接 3.07 秒，阻塞式需 50 秒）；ARM 上用 `scripts/bench_gevent_db.py` 复测 |
| JSONB 不建 GIN | 按字段查 `raw_response` 全表扫描 | DDL 已含，新增 JSONB 查询前先看执行计划 |
| 单列外键引用租户表 | 外键检查绕过 RLS，可挂到别的客户的数据上 | 复合外键 `(x_id, workspace_id)`；自检 ④ 兜底（《数据库设计》§3.4） |
| 视图不加 `security_invoker` | 视图以 owner 身份读底表，RLS 失效，读出其他客户数据 | 所有视图 `WITH (security_invoker = true)` |
| 备份脚本没有 `pipefail` | `pg_dump` 失败、`age` 成功，半截备份被当成功（已实测产出 200 字节空文件） | `set -euo pipefail` |
| 迁移 SQL 用 SQLAlchemy `text()` 执行 | `:name` 被当成绑定参数、带参执行又会解析 `format('%I')` 的 `%` | 迁移用底层驱动原样执行整个 SQL 文件（`migrations/helpers.py`） |

### 框架与工具（M0 实际踩到）

| 坑 | 后果 | 做法 |
|---|---|---|
| FastAPI 带 `yield` 的依赖默认 `scope="request"` | 提交发生在**响应发出之后**，提交失败时客户端已收到 200 | 事务会话依赖一律 `Depends(..., scope="function")`（`app/api/deps.py`） |
| FastAPI 0.143 的 `app.routes` 不再展开子路由 | 遍历路由的越权测试拿到空列表，**全部断言空转通过** | 从 `app.openapi()` 枚举，且枚举为空时直接失败（`tests/security/test_idor.py`） |
| 在 `helpers.py` 里 import `migrations.env` | Alembic 用别的模块名加载 env.py，import 会再跑一遍迁移，两条连接在 `alembic_version` 上死锁 | 共享配置放 `helpers.py`，由 env.py 引用 |
| 客户端地址不是合法 IP（Unix socket、畸形代理头、测试客户端） | 写入 `INET` 列报错，整个登录请求失败 | `client_meta()` 校验 IP，非法记 NULL |
| 新版 ruff 会格式化 Markdown 里的代码块 | 文档示例被改写、对齐注释丢失 | `pyproject.toml` 中排除 `开发文档/` |
| 安全测试只跑"通过" | 无法区分"真的安全"和"测试没测到" | 关键安全测试要做一次反向验证：故意破坏权限检查，确认测试会失败（M0 已对越权测试做过） |

### M1 实际踩到

| 坑 | 后果 | 做法 |
|---|---|---|
| 入队后立即投递提交，同时轮询周期也扫 `pending` 任务投递 | 同一任务被两个 Worker 同时提交，重复扣费 | 提交前先**认领**：`UPDATE ... SET status='submitting' WHERE status='pending' RETURNING id`，拿不到就退出；进程崩溃遗留的 `submitting` 超过 5 分钟按「提交超时」处理（下次先查再重提），见 §3.3 |
| `oss2`（依赖 `crcmod`）没有 arm64 预编译 wheel | 服务器上安装要现场编译，或静默退化成纯 Python 的 CRC | 截图上传改用 `boto3` 走 OSS 的 S3 兼容接口（SigV4、虚拟主机寻址）；**首次部署实测上传与签名 URL**（《部署与运维方案》§9） |
| JSONB 列里写 `Decimal` / `date` | 标准 `json.dumps` 直接报错，整条结果入库失败 | engine 配 `json_serializer`（`app/db/session.py`）：整数值的 Decimal 转 int、其余转 float，日期转 ISO 字符串；金额本身仍走 `NUMERIC` 列 |
| 测试往全局表（`price_table`、`system_setting`、`alert_rule`）写数据不清理 | 其他测试的断言随执行顺序变化，单独跑通过、一起跑失败 | 写全局表的测试用 fixture 收尾清理；新增测试文件时**单独跑一遍**再整体跑 |
| `pyproject.toml` 的 `addopts` 已含 `-q`，命令行再加 `-q` | 两级安静，**连通过/失败汇总都不打印**，容易误以为全过 | 命令行不再叠加 `-q` |
| `.env` 里留空的可选项（`GEO_PROVIDER=`、`CALLBACK_SECRET=`） | pydantic-settings 默认把空值当空字符串，枚举与最小长度校验失败，**照模板复制的 `.env` 启动不了** | `env_ignore_empty=True`：留空 = 未配置、取默认值；有单测直接解析 `.env.example` |
| 心跳地址只从进程环境变量读 | 宝塔计划任务不带环境变量，`Settings` 也不会把 `.env` 里没声明的键导出，**外部心跳永远不报到**，心跳服务天天误报或干脆没人发现任务没跑 | `app/core/heartbeat.py` 先读环境变量、再读 `.env`；有单测 |
| 截图 key 列用 `NULL` 同时表示「待转存」和「供应商没给截图」 | 没截图的结果被清扫任务反复扫描，堆积告警误报 | `NULL` = 待转存，`''` = 本条没有截图，其余为 OSS key，见 §3.6 |

### M2 实际踩到

| 坑 | 后果 | 做法 |
|---|---|---|
| 指标直接读 `raw_answer` 的判定列 | 人工校正不回流，看板一直展示已知错误的判定 | 一律读 `answer_effective` 视图；它没有 ORM 模型，用 `table()` 描述列（`services/metrics.py`）。测试里校正一条，看板分子立刻加一 |
| 汇总时对比率求平均 | 样本量不同的两天等权，结果偏向小样本（如 90% 与 10% 平均成 50%，实际是 18%） | 一律先加计数再算比率，`Counts` 只存计数（有单测） |
| 看板默认窗口截到「今天」 | 数据日期晚于今天的测试数据（及时区边界上的数据）整窗为空 | 默认截到该品牌最近有数据的一天，接口同时返回 `latest_run_date` |
| 自有域名、竞品域名、登记文章变了不重算 | 三色与四象限停在旧清单上，客户刚登记的文章永远「没被搜到」 | 同一事务里 `sources.reclassify` 重算该品牌历史信源 |
| Vue 可选布尔 prop 缺省时被当成 `false` | 用 `!== false` 判断默认显示，结果筛选项全部消失 | `withDefaults` 显式给默认值 |
| 路由还没解析完首个地址就挂载 | 首帧拿不到 `route.meta`，登录页被渲染成后台外壳并发出未登录请求 | 先 `router.isReady()` 再 `mount` |
| TypeScript 7（原生重写版） | `openapi-typescript` 只认 TypeScript 5，类型生成失败 | 锁定 TypeScript 5.9.3；新增前端依赖同样只选发布满两周的版本 |
| 在仓库目录里启动 Redis 再 `git add -A` | Redis 快照 `dump.rdb` 被提交进仓库 | 已加入 `.gitignore`；本地 Redis 用 `--dir` 指到仓库外 |

### M3 实际踩到

| 坑 | 后果 | 做法 |
|---|---|---|
| 越权测试只拿对方的 `workspace_id` 去访问 | 被工作区校验在第一步挡掉，**「自己的工作区 + 别人的品牌 / 子资源 id」这种组合没人测**：端点漏了 `brand_or_404` 时，RLS 让它返回 200 空结果，测试照样通过（反向验证时发现） | `test_own_workspace_with_foreign_ids_is_404`：路径里换成攻击者自己的工作区，GET 一律要求 404，写操作不得成功或返回 409 |
| 供应商字段名写进注释、文档字符串 | 架构纪律检查（`check_code_rules.py`）失败——规则对注释同样生效 | 说人话：「信源列表」「被引用」，不写供应商字段名 |
| 热力表把 0 也上色 | 暗色下最浅的一档贴近背景色相却仍是饱和蓝，「0 被引」看起来像有数据 | 被引 0 次、或出现次数太少的格子不上色，留白就是「冷」；格内始终写 x/n |
| 能力降级补算放在任务收尾之后（异步） | 收尾触发的归因读到的是没补算的判定（全部当成「未提及」），白花一次中高端模型的钱，结论还是错的 | 补算放在拉取之后、收尾之前（`polling.fetch_task`）；归因前再查一次，还有没补完的就暂缓、不写结果，留给每日兜底 `generate-attributions` |
| 用数据库锁防止同一问题被重复归因 | 调用模型期间要一直持有连接与事务（违反《部署与运维方案》§3.1 的连接纪律），一次归因一两分钟，连接池很快耗尽 | Redis 锁（`app/core/locks.py`：`SET NX EX` + 令牌比对释放），拿不到就跳过；结果行的状态判断兜底幂等 |
| 手动「重新生成」失败时整行覆盖 | 原来成功的归因被一条失败记录替换，运营中心反而什么都看不到 | 失败写入带条件 `WHERE status <> 'succeeded'`，强制重来只有成功才覆盖（有测试，已反向验证） |
| 规则「某行的变量为空就整行省略」 | 品牌名与别名写在同一行时，没有别名的品牌连品牌名也一起被省略，模型不知道在分析谁 | 必填变量与可选变量不放同一行；prompt 单测覆盖空变量 |
| 用 `pkill -f <模式>`、`ps aux \| grep <模式>` 找开发服务的进程 | 模式也出现在执行这条命令的 shell 自己的命令行里，把自己一起杀掉（退出码 144）；方括号技巧挡不住同一命令行里后面再出现的完整进程名 | 按端口查 PID（`fuser 8000/tcp`；这个容器里没有 `ss`）再按 PID 停 |
| 下载文件名用中文 | 部分系统环境（无头 Chromium、C 语言环境的 Linux）下浏览器把中文文件名换成 `download` | 导出 PNG 的文件名只用 ASCII（`geo-w1-b1-日期-时间.png`），中文的品牌与图表名画在图片底部 |
| 新接口按「今天」截窗口，其他监测接口按「该品牌最近有数据的一天」 | 测试数据（及跨零点、补跑的数据）落在窗口外，准确率趋势一片空白，和看板对不上 | 品牌级接口统一默认截止到最近有数据的一天（`end` 可传）；没有品牌上下文的跨客户队列才按今天 |
| 告警规则只按「启用中」查 | 停用一条规则时，`raise_alert` 查不到它就按默认静默期照常推送，**界面上的「停用」什么都没停** | 先找最具体的那条规则（客户级优先，不论是否启用），停用就不记录不推送；critical 级（余额耗尽）不受停用影响（有测试，已反向验证） |
| 用「缺必填字段」的数据测「多余字段会被拒绝」 | 缺字段本来就会失败，`extra="forbid"` 拿掉后测试照样通过（反向验证时发现） | 用「合法字段 + 一个拼错的键」测 |
| 两个接口模块里有同名的 Pydantic 模型（`PlatformOut`、`TaskOut`） | OpenAPI 把它们改名成 `app__api__…__PlatformOut`，前端原来引用的类型名悄悄消失，类型检查才报错 | 新模型按用途起名（`DictPlatformOut`、`TaskCreatedOut`）；生成类型后检查 `schema.d.ts` 里没有 `app__api__` 开头的名字 |

### M4 实际踩到

| 坑 | 后果 | 做法 |
|---|---|---|
| 抓取用户填的网址时直接 `httpx.get(url)` | 服务器可被当跳板读内网：数据库、Redis、云厂商元数据地址（169.254.169.254）；只校验一次域名还会被 DNS 重绑定绕过，跟随跳转也会绕过 | `app/core/safe_fetch.py`：解析出的每个地址都必须是公网地址，**直接连校验过的 IP**（`Host` 头与 TLS 证书校验仍用原域名，httpx 的 `sni_hostname`）；不自动跟随跳转、每一跳重新校验；只许默认端口；`trust_env=False` 不走代理（有测试，已反向验证） |
| API 在请求事务里建好文档再 `.delay` 派发任务 | 测试里 Celery 同步执行，任务另开连接读不到还没提交的行；生产里任务也可能先于提交被 Worker 取走 | 服务层自己开会话写入并提交，API 拿到 id 后再派发（沿用手动补跑的做法） |
| 必填的查询参数（`?q=`） | 「本客户 + 别人的品牌」的越权用例先撞上参数校验返回 400，不是要求的 404 | 查询参数给默认值，`brand_or_404` 之后再校验并返回 422 |
| 又一次出现同名 Pydantic 模型（`TaskOut`） | 与 M3 同一个坑：OpenAPI 把两边都改成 `app__api__…` | `scripts/export_openapi.py` 发现改名直接失败（CI 前端检查会跑它）；知识库的模型统一加 `Kb` 前缀 |
| 为向量列引入 pgvector 的 Python 包 | 多一个依赖，只为一列 | 不映射向量列，读写都走 SQL：`CAST(:v AS vector)`、`<=>` |
| 部分切块有向量、部分没有时照样走向量检索 | 没向量的切块整片检索不到，而且没人察觉 | 品牌下全部可用切块都有当前模型的向量才用向量检索，否则整体按关键词，并在试检索与列表上注明原因 |
| 候选池「打分类建议」按钮的条数按当前筛选算，分类却对全品牌做 | 按钮写 6 条、实际处理了 15 条，用户以为多花了钱 | 计数与动作同一个范围：条数按品牌整体算，按钮写明「全部待处理候选」 |
| 字面相似度（相邻两字的 Jaccard）判断问题重复 | 「蛋白粉怎么选」与「蛋白粉该怎么选呢」只有 0.57，「一天吃多少」与「一天吃几次」却有 0.56——一个门槛分不开 | 两个门槛：扩词入池时 ≥ 0.6 才自动丢弃（宁可漏，不误删）；已有问题之间按 0.5 给合并建议、人工确认，门槛页面上可调 |
| 验收脚本在前端路由跳转后用 `networkidle` 判断数据已加载 | 客户端跳转时请求还没发出就判定空闲，按钮还没渲染，脚本误以为不需要那一步 | 等待具体的元素或文字出现 |
| 本地存储的「签名链接」是 `file://` | 开发环境的配图在浏览器里显示不出来，而 CSP 又不放行 `blob:` | 配图走鉴权接口读取，前端转成 `data:` URL 显示，开发与生产同一条路径 |
| 任务外壳把所有异常都再抛出去 | 测试里 Celery 同步执行，「模型输出不合格」这类预期内的失败直接冒成请求的 500 | 预期内的失败（模型调用失败、输出不合格、对象已不存在）只记到任务上；意外异常照样抛出进日志 |
| 文件头合法、内容损坏的图片 | 导出 Word 时 python-docx 解析失败，整篇导出 500 | 单张图片失败写「配图无法读取，请重新上传」，其余照常导出（有测试） |
| 编辑页在生成进行中就显示空的编辑框 | 用户在生成中的稿子上打字，保存按钮却一直不可用 | 生成中显示「正在生成」状态，有正文才给编辑框 |
| 重启 Celery Worker 时又用 `ps \| awk` 按名字找进程 | 同一条命令后面就是启动 Worker 的完整命令行，把执行命令的 shell 一起杀了（与 M3 同一个坑） | Worker 启动带 `--pidfile`，按 pidfile 停；查杀与启动分成两条命令 |
| 新建的租户表只加了 `workspace_id` 列、忘了开 RLS | 应用层少写一个过滤就是跨客户读，数据库不兜底；评审时很难一眼看出 | 测试遍历所有带 `workspace_id` 的表，断言 `ENABLE` 与 `FORCE ROW LEVEL SECURITY` 都开着（`test_every_tenant_table_forces_rls`，已反向验证）；迁移 014 的 `article_review` 照此建 |
| `/articles/review-stats` 声明在 `/articles/{article_id}` 之后 | 路径先匹配到详情接口，`review-stats` 当成文章 id 校验失败返回 422 | 固定路径的接口写在带参数的同级路径之前 |
| 审核员在审核台改完稿直接点通过 | 检测结果对应的是改之前的稿，敏感词可能是改的时候加进去的 | 检测结果记标题 + 正文的哈希，通过与提交一样要求检测是当前稿的；审核台左栏可改、改完必须重测 |
| 测试里用 `mock_llm.calls[-1]` 取生成时的 prompt | 生成完成后自动跑检测，最后一次调用变成了 `ai_detect`，断言莫名失败 | 按 `meta["task_type"]` 找对应的调用 |
| 共用的测试夹具从另一个测试模块 import | ruff 报 F811（夹具名作参数时被视为重复定义），各模块各写一份又容易走样 | 放进 `tests/integration/conftest.py` |
| 禁用的输入框与可编辑的长得一样 | 审核通过的稿子看起来还能改，点进去才发现打不了字 | 全局给 `input / select / textarea:disabled` 换底色、弱化边框，文字保持可读 |
| 只有 owner / operator 能用的端点直接用 `require(权限)` 做依赖 | 审核员带着自己的客户 id、别人的品牌 id 请求，先撞上权限返回 403 而不是 404，越权测试失败 | 依赖里先 `brand_or_404` 再判权限：别人的品牌一律 404，本客户没有权限才 403（与文章模块的读权限同一做法） |
| 引用追踪按 `source_type == 'manual'` 判断「外部登记」 | 手动入口生成的文章 `source_type` 也是 manual，系统内发布后在追踪页被标成外部文章 | 回填链接写的 `article_url` 带 `account_id`，有账号就是系统内发布 |
| 到期提醒扫的是全部客户 | 集成测试共用一个库，别的测试留下的到点排期混进来，条数对不上 | `send_reminders` 可只处理一个客户（测试用，也作为 `publish-reminders --workspace` 手动补推） |
| argparse 的帮助文字里写了「1%」 | 帮助会做 `%` 格式化，`python -m app.cli --help` 直接崩溃（早就存在、一直没人跑过 `--help`） | 写成 `%%`；单元测试逐个命令渲染帮助（已反向验证） |
| 新建排期后限流预检的提示没更新 | 预检只在表单变化时重算，发布、改期之后还显示旧的冲突 | 数据重新加载后递增版本号，预检跟着重算 |
| 「按效果排序」的测试数据恰好也是按更新时间的顺序 | 去掉排序代码测试照样通过，排序等于没测（反向验证时发现） | 造数据时让被引用的文章先发布，默认顺序与效果顺序相反，断言两种顺序都对 |
| 页面的操作封装 `act(fn, 提示)` 在回调结束后统一写提示 | 回调里自己写的「已新建 v3」被空提示覆盖，用户以为没保存成功又点了一次（多出一个版本） | 回调可以返回提示文字，`act` 优先用它 |
| 版本列表一行放太多列和按钮 | 1366 宽也横向溢出，点按钮时表格被滚动，左边的勾选框和版本号看不到 | 合并列（版本下面写改了什么、状态下面写模型、指标两两合并），操作区按钮可换行 |
| 测试按 `relname LIKE 'raw_answer_2%' LIMIT 1` 取一个子分区 | 没按类型过滤也没排序，同名前缀的还有索引；分区页测试做过 GRANT / REVOKE 之后 pg_class 的物理顺序变了，取到了索引，「直查子分区被拒」测试报错（与权限无关） | 加 `relkind = 'r'` 并排序 |
| 从别的验收脚本截取「登录」片段时少截了最后一行 `waitForURL` | 登录还没完成就跳页面，整页停在登录页，看起来像是新页面的权限问题 | 共用片段整段复制；脚本失败先看截图停在哪一页 |
| 新测试复用监测造数（固定日期 DAYS） | 留下的成本记录让按日期汇总全部客户的对账测试对不上（按文件名排序，新测试先跑）；单独跑都通过，全量才失败 | 复用固定日期造数的测试，用完清掉自己客户的成本记录（夹具里收尾） |
| 国产模型做 A/B 时单价表里没有它 | 路由与版本绑定要求模型有价（成本中心要记账），只能去改数据库 | 同一页补录模型单价（审计留痕）；生产还要求 `LLM_OPENAI_COMPAT` 里配了地址 |
| Playwright 用中文路径 `setInputFiles` | 文件没选上（`files.length == 0`），页面提示「请选择文件」，看起来像前端的 bug | 验收脚本改用内存文件对象（`{name, mimeType, buffer}`）传中文文件名 |

### M5 实际踩到

| 坑 | 后果 | 做法 |
|---|---|---|
| 测试夹具造了业务上不可能出现的数据（不绑定客户的 operator / reviewer；一个客户账号绑两个客户） | 应用层的校验没拦住测试自己造的数据，迁移 015 把规则落成约束后，6 个认证测试因违反约束失败 | 夹具按真实规则造数（内部角色绑一个客户）；原用例要验的点不变（「已有账号接受新邀请必须输原密码」改为对同一客户重发邀请） |
| 客户角色带「查看监测数据」功能点，`workspace_access` 只认功能点、不认账号类型 | 客户账号能读自己客户在 `/api/admin` 下的全部数据（看板、问答、文章……），这些接口不是按「零泄露」设计的 | 管理端路由整体挂 `require_internal`；测试让客户账号遍历全部管理端路由，修复前 `GET .../brands` 返回 200，修复后全部 403 |
| 前端登录后并行请求 `me` 与 `/api/admin/workspaces`，客户账号的那一个 403 | 浏览器把 403 记成控制台错误；客户账号多一次无意义的请求 | 登录与刷新接口返回 `user_type`，客户账号不发管理端请求；内部账号仍两个请求并行（I-01） |
| 204 响应没有正文，`openapi-fetch` 不去读它 | 浏览器一直挂着这个请求，页面关闭时记成 `ERR_ABORTED`（验收脚本报「失败请求」，用户看不到） | `authFetch` 遇到 204 先把空正文读完再交给 `openapi-fetch` |
| 新页面用了 `.small`、`.nowrap` | 这两个类是各页面自己的局部样式，不是全局类，新页面里不生效：手机上状态列被挤成竖排 | 用到就在页面的局部样式里定义；窄屏用全局的 `.hide-sm` 藏次要列 |
| 两个分栏共用一张表 | 手机上在一栏里横向滚动后切到另一栏，第一列在可视区外 | 表格容器按分栏 `:key` 重建 |
| 告警推送成败只看 HTTP 状态码 | 企业微信、飞书出错时（地址失效、签名不对、关键词不符）HTTP 照样 200，失败被记成「已推送」，「告警链路实测有效」形同虚设 | 按返回体的 `errcode` / `code` 判定；本地 HTTP 桩回 `200 + 错误码` 的用例，判定改回状态码即失败 |
| 默认告警规则的渠道全是企业微信 | 服务器只配了飞书时，一条告警都推不出去，测试消息却能发通 | 规则里的渠道一个都没配置时改推已配置的渠道，结果里标 `fallback` |
| `httpx` 的 INFO 日志带完整请求地址 | 企业微信 webhook 的密钥（`?key=`）、飞书 token、心跳令牌写进 app.log / worker.log / 计划任务输出 | `configure_logging` 把 `httpx`、`httpcore` 压到 WARNING；在 `httpx` 日志器上挂收集器的测试，恢复原级别即失败。已上线的服务器要换机器人地址、清旧日志（《运维手册》§3.15） |
| 测试里看不到 `httpx` 的日志 | 测试会话开头跑 alembic 迁移，`fileConfig` 默认禁用已存在的日志器，第一版「日志里没有地址」的断言在修复前就通过了，验不到东西 | 测试里先恢复日志器（`disabled = False`）再验，并确认修复前确实失败 |
| 全局告警按标题算静默期 | 共用一个库，别的用例刚发过同标题的告警，这次被静默吞掉，端到端测试偶发失败 | 用例开头先删掉同标题的旧告警；造的超时任务用完即删，不然后面每个轮询周期都把它们算进去 |
| 「客户与套餐」表在手机上（M2 起） | 列太多，客户名被挤成一字一行 | 窄屏收起套餐、本月消耗、品牌 / 账号三列 |
| 时间窗口、数据断层、作品引用统计写在管理端的 API 层 | 客户端不许 import 管理端，要么复制一份（两份口径迟早分叉），要么违规 | 挪到 service 层（`metrics.resolve_window` / `data_breaks`、`analysis.citation_stats` / `milestones`），两边共用计算、各自定义返回 |
| 零泄露测试第一次跑就全绿 | 全绿不代表测到了东西 | 逐道反向验证：字段名扫描拦得住 `cost`，却拦不住把推理过程换个名字（`analysis_text`）塞进去——这一条靠金丝雀测试抓到。两道缺一不可 |
| 对照组问题 | 它是我们扣大盘波动用的内部基线，客户问答明细里出现会让客户以为「我们在监测一个和我无关的问题」 | 客户的问答列表、详情、问题数都只算核心 / 重要 / 长尾；对照组只以聚合数字作为基线出现 |
| 数据库挡不住「内部账号挂客户角色」 | 账号类型跨两张表，只有应用层校验；万一被绕过，客户端接口只看角色就会放行 | 客户端作用域按账号类型把关（内部账号即使挂了客户角色也 403），有测试 |
| 客户视图与管理端共用一个前端包 | 主包里有系统名和「Prompt 与模型」「成本与服务费」这类路由名，客户打开开发者工具就能看到，白标做不彻底 | 客户视图单独一个入口 `client.html`；构建后从它出发顺着 import 链检查能加载到的每个文件，没有系统名与 `/api/admin` |
| 又一次用了存储的签名链接显示图片 | 本地存储的签名链接是 `file://`，开发环境里 logo 显示不出来、浏览器报错 | 与 M4 配图相同：接口给「有没有」，图片经鉴权接口读字节，前端转 data 地址 |
| 用 `position: absolute` 把文件框藏在按钮文字后面 | 没有定位的祖先时参照整页，不受表格横向滚动容器的裁剪，手机上页面被撑宽 179px | 按钮加 `position: relative` 把文件框圈住 |
| 首次加载就要跳到另一个入口 | 路由守卫里 `location.assign` 后返回 `false`，中断了初始导航，`router.isReady()` 抛出未处理的异常 | 挂载之前先看账号类型，该跳直接跳，不进路由；守卫只管应用内的跳转 |
| 上传文件时把 `FormData` 直接当 `body` 传给 openapi-fetch | 它会按 JSON 序列化，发出去的是 `{}`（这次在写完自查时发现，没进验收） | 沿用知识库上传的写法：`bodySerializer` 原样交出 `FormData` |
| python-pptx 的默认模板 | 文件属性里写着「generated using python-pptx」、最后修改人是它作者的名字，客户右键看属性就知道是程序生成的 | 作者、最后修改人改成交付品牌，备注等清空；测试解包检查 `docProps`（含图表内嵌数据表），不覆盖即失败 |
| 在 PPTX 的 XML 里不分大小写搜「GEO」 | 每页都命中——形状几何的标签名是 `prstGeom` | 只在文字节点（`<a:t>`）里按大小写搜系统名；「python-pptx」这类痕迹才扫整个 XML |
| python-pptx 只收 png / jpg 等，不收 webp；只设 `font.name` 写的是西文字体 | webp 的 logo 放不进封面；中文落到主题字体 | logo 一律用 Pillow 转成 png 再放（顺手去掉图片元数据）；每段文字另设东亚字体 `a:ea` |
| 下期计划素材里放检索词缺口的词本身 | 模型会把输入「转述」进正文，报告发给客户就等于把检索词（口径 4 的核心差异化）交出去；人工审阅不一定看得出来 | 素材只给缺口数量与涉及的问题，未发布文章的标题也不进；Mock 模型把输入原样写进正文，金丝雀测试据此覆盖报告正文与 PPTX。反向验证：把检索词放回素材，集成测试与两道金丝雀测试都失败 |
| 报告测试的夹具用回答的入库时间推算文章发布时间 | 入库时间是跑测试的当天，不是监测日，文章落在报告周期外，「本期发布的内容」为空，断言失败 | 发布时间写死在周期内 |
| Mock 脚本给报告排了两次 `invalid` | 正文类任务不按 Schema 重试，一次不合格就失败；第二个 `invalid` 被紧接着的重新起草吃掉 | 只排一次；注释写明正文类任务不重试 |
| 模板里用 `<component :is="b.kind">` 渲染两种列表 | vue-tsc 不会按 `:is` 收窄联合类型，`b.items` 类型检查报错 | `ul` / `ol` 分开写 `v-else-if` |
| 编辑页「有没有改过」拿最新返回的数据比 | 起草完成后重新取数，空表单与新数据不一致被当成「改过」，正文再也填不进编辑框（浏览器验收时发现，接口测试测不到） | 对照「上次载入表单的内容」；起草完成、保存、审阅后都重新载入 |
| 效果表一行放七列、比率写成「62.0%（145/234）」 | 编辑页的预览栏只有六百来像素宽，标题列被挤成一字一行 | 比率分两行（值 / x/n），对照组变化并进净变化格，置信度的理由放到整行宽的下一行 |
| 模型输入里的置信度是 `low` / `high` | 模型原样抄进正文，客户看到英文枚举值 | 输入里写「高 / 中 / 低，仅供参考」 |
| 跨客户校正队列的测试（M3 起）断言自己造的回答在随机抽的 100 条里 | 共用的测试库里前面的用例也有当天的回答，池子一大就偶尔抽不到，全量测试偶发失败（本批跑全量时碰到一次，单跑必过） | 每次抽样相互独立，抽到两个客户都出现为止（最多 30 次）；不改抽样逻辑本身 |
| 导出计数的并发测试只跑一轮 8 个线程 | 竞争窗口很窄，去掉咨询锁后三次里只失败一次——这样的测试守不住什么 | 跑 6 轮、每轮 12 个线程、每轮一个新账号；去掉锁连续四次都失败，加上锁通过 |
| 报告编辑页左栏用 `position: sticky` | 左栏比一屏高（正文框 + 校验 + 推送），下面的卡片要等右边的预览滚到底才露出来（第 5 批起就有，这次加推送卡片时在截图里看出来） | 左栏限高为视口高度、自己滚动；窄屏取消 |
| 第 5 批的报告测试按 `object_type = report` 列审计动作 | 下载算导出以后，同一份报告多了 `export` 记录，断言失败 | 只取 `report_` 开头的动作 |
| 推送测试按审计记录的先后断言 | 没写排序，取回来的顺序不定 | 按 id 排序 |
| 「客户入口的包里没有系统名」只在第 4 批验收时手动查过 | 第 5 批的报告预览复用了指标卡、趋势图等共用组件，这些不在 `web/src/client/` 下，源码检查管不到，客户入口的包已经比当时大 | 扫构建产物进 CI（`check_client_bundle.py`）：从 `client.html` 出发跟着引用走遍能加载到的文件；往共用组件写「GEO」，源码检查漏过、它拦住 |
| 第 1 批的验收脚本收尾时重跑失败 | 脚本还按第 1 批的落脚页 `/c` 等待，第 4 批起是独立入口 `/c/`；固定的邀请邮箱上次已经接受过，重跑走的是「已有账号」分支 | 脚本按现状改：等 `/c/` 与客户首页内容；每次用新邮箱。验收脚本也要随功能演进维护，否则收尾回归时它先坏 |

### M6 实际踩到

| 坑 | 后果 | 做法 |
|---|---|---|
| 存储接口的方法起名 `list` | 类体里后面的注解 `keys: list[str]` 解析到了这个方法，应用一导入就 `TypeError: 'function' object is not subscriptable` | 改名 `list_keys`；方法名别用内置类型的名字 |
| 本地存储按前缀列举时，前缀恰好是个目录就只在它下面找 | `screenshots/1` 漏掉 `screenshots/10/...`，与 OSS「按字符串前缀匹配」的语义不一致；按客户扫残留时要么漏要么多 | 不以 `/` 结尾的前缀一律从上一级目录找再按字符串过滤；按客户的前缀全部以 `/` 结尾（`workspace_prefixes()`，单元测试断言两个客户的前缀互不包含） |
| 导出包的工具痕迹检查扫了全部内容 | Mock 数据的信源链接里带 `utm_campaign=geo`，PPTX 的 XML 标签里有 `prstGeom`，检查误报；真实数据里 AI 平台给的链接同样可能带这些字 | 金丝雀查全部内容；系统名只查我们自己写的文字（文件名、说明、清单、CSV 表头、PPTX 的文字） |
| 验收脚本发起第二份导出后等「可下载」 | 上一份导出那一行本来就是「可下载」，脚本没等打包完就往下走，截图里留着「打包中」 | 等页面的「打包完成」提示；截图前断言没有还在打包的行 |
| 第 0 批推上去 CI 红在 `test_refresh_rotates_token`（与本批无关的认证测试） | requirements 只锁了直接依赖，CI 装到了更新的 starlette 1.10 / httpx2 2.16；测试往 cookie 罐里追加一个同名 cookie 去试旧 token，新旧两个都会发出去，服务端读到哪个取决于测试客户端排列 Cookie 头的顺序，新版本里反了过来。服务端的轮换本身没问题 | 本地装上 CI 的版本复现失败；测试先清空 cookie 罐再放回旧 token。本地依赖与 CI 对齐。间接依赖不锁版本的问题记进 §8 待办 |
| 本地 API 进程启动时没带 `--reload`，改完代码直接跑浏览器验收 | 页面拿到的还是旧接口的返回（没有截止日字段），验收脚本等不到元素超时 | 改了后端就按 pidfile 重启 API 与 Worker 再验收 |
| 删除测试先断言「没下载导出包」再造一个运行中的任务 | 前置条件按「先看有没有在跑的任务、再看导出包」的顺序报错，测试期望的错误码与实现的先后不一致 | 测试按实现的先后排：有任务在跑先报 `JOB_RUNNING`，任务结束后才轮到 `EXPORT_REQUIRED`——先让人等任务跑完，比先让人去导出更合理 |
| 本地存储删文件只删文件 | 删完留下一串空目录，目录名里带着客户与文章的 id | 本地实现删文件后把空了的上级目录一起删掉（单元测试断言） |
| 客户列表的状态列加了一行不换行的截止日 | 手机上表格整体变宽，操作列被挤成一字一行，每行高四五百像素 | 截止日那行允许换行；操作列的按钮各自不换行、按钮之间换行 |
| 收尾重跑第 1 批的验收脚本 | 第 2 批把「客户与套餐」行里的入口从「数据导出」改名为「客户数据」，脚本还按旧名字找 | 脚本按现状更新（M5 收尾同样踩过：验收脚本也要随功能演进维护） |
| 跑全量测试的同时又单独跑了几个测试、中途还装了依赖 | 测试会话开始时会重建 `geo_test` 库，两个 pytest 共用一个库互相把对方的数据删掉，全量结果一片红、不可信 | 全量在跑时不再起别的 pytest、不动依赖；要并行就换库名（目前不支持，等它跑完） |

### M7 实际踩到

| 坑 | 后果 | 做法 |
|---|---|---|
| 自检用应用角色读迁移版本 | `geo_app` 对 `alembic_version` 本来就没有权限（权限自检 ① 特意把它排除在外），一跑就报「连不上数据库」，后面的检查全被跳过 | 迁移版本改由迁移角色读，与权限自检用同一个连接 |
| 自检模块在顶部导入 alembic | alembic 导入时按 INFO 级打印七行 `setup plugin ...`，混在自检输出的最前面 | 用到时才导入，导入前把 `alembic` 日志调到 WARNING |
| 开发库建库时用的是集群默认时区 UTC | SQL 里 `timestamptz` 转日期按 UTC 算，与生产（compose 里 `timezone=Asia/Shanghai`）不一致，自检标黄 | 开发库 `ALTER DATABASE geo SET timezone TO 'Asia/Shanghai'`；测试库每次新建，CI 的数据库容器带 `TZ` |
| 心跳宽限表只列了 9 个任务 | M3 – M6 新加的计划任务没补进去，首次部署照表在心跳服务里建检查会漏一半 | 宽限收进计划任务清单，表格由测试逐行核对，`crontab` 的注释里也带着 |
| 测试读项目根目录的 `.env` | 在服务器上跑越权测试时，生产的告警 webhook、心跳地址、Redis 都会被测试读到 | `.env` 位置收进 `config.dotenv_path()`，测试夹具设 `GEO_DOTENV=none`；`REDIS_URL` 指测试用的 15 号库 |
| 在生产的 PostgreSQL 里建测试库 | 角色是集群级对象：`geo_app` 已存在且是生产密码，测试用固定密码连不上（若迁移会改密码，更会把生产搞坏） | 越权测试放进与生产同镜像的临时容器，跑完删除 |
| 部署脚本检查失败时在函数里 `return 1` | `ERR` 陷阱不触发，少了「失败于哪一步、改没改东西」的结论 | 统一走 `die`（打印原因后 `false`），由 `ERR` 陷阱按阶段收尾；流程测试断言这一行 |
| 重启命令后面接关闭锁描述符的重定向 | `cmd1 & cmd2 10>&-` 的重定向只作用于最后一条命令，重启脚本里后台拉起的进程继承了计划任务的锁，部署结束后计划任务一直被跳过 | 整组加花括号 `{ 重启命令 ; } 10>&- …`；流程测试用「后台 sleep + echo」的重启命令验证锁已放掉 |
| RLS 的策略是「owner 或本客户」的 OR | 规划器用不上 `workspace_id` 开头的索引，只靠 RLS 限定客户的查询会扫时间窗内**全部客户**的分区：15 个客户时「最近检测日期」每个品牌 130 ms，跨客户总览 3.5 秒 | 迁移 017 加按品牌查回答的索引；子表的计数逐行关联；待办计数显式写客户条件。新写按客户的查询：要么按品牌过滤，要么显式写 `workspace_id`，不要只靠 RLS |
| psycopg 把执行到第 5 次的语句转成服务端预备语句 | PostgreSQL 随后换成通用计划：日期参数未知、分区裁不掉、行数靠猜——同一个接口第 6 次起从 0.6 秒变成 16 秒，测一两次发现不了 | 应用角色 `plan_cache_mode = force_custom_plan`（迁移 017）；压测每个接口热请求跑 8 次，越过切换点 |
| 「先按日期把信源聚合成表、再左连接」 | RLS 让规划器把外层（本品牌的回答）估成 30 行，实际 1.4 万行，于是选嵌套循环、把整张聚合重跑 20 遍：问答明细 92 天 5 秒 | 改为逐行关联的 LATERAL 子查询，走 `(answer_id, run_date)` 索引，分页只算要显示的行 |
| 试过在会话层给所有 ORM 查询统一注入 `workspace_id` 条件 | 与查询里已有的品牌条件叠加后被当成相互独立，行数估得更小，问答明细直接超时 | 撤回；只在确实缺客户条件的地方显式写 |
| 跨客户总览每个品牌分别查本期、上期、按问题 | 每个品牌 8 次查询，随客户数线性增长 | 两期一次查（按日期拆开）、合计由按问题的计数相加；各客户并行（4 个线程，小于每个 API 进程的连接池） |
| 页面代码在登录态确认之后才开始下载 | 跨境往返 250 ms 时，刷新令牌、下载页面代码、拉数据串成三段，首屏多等约 0.3 秒 | 入口启动时就按当前地址预取页面代码（`lib/prefetch.ts`） |
| 数据库刚重启就量首屏 | 缓存是冷的，第一轮问答明细首屏 7.3 秒；预热后 2.0 秒 | 量之前先把各接口跑一遍；冷缓存的数字单独记 |
| 宝塔站点配置自带按扩展名匹配的正则 location | Nginx 里正则优先于普通前缀：实测 `/assets/*.js` 的一年长缓存被改成 12 小时，`/api/…/x.png` 被当成静态文件（Nginx 自己 404，到不了 API） | 我们的 location 除 `/` 外一律 `^~`，粘贴时顺手删掉那两段；`deploy/nginx-site.conf` 与《部署与运维方案》§10 由测试逐条核对 |
| 宝塔建站默认开「防跨站攻击」 | 在网站目录里写 `.user.ini` 并 `chattr +i`；网站目录若直接选 `web/dist`，部署脚本替换前端时删不掉旧目录，失败在迁移之后 | 先用默认目录建站、申请证书，关掉防跨站再改网站目录；手册里加一条 `ls` 确认 |
| 按《部署与运维方案》§7 禁用了 Redis 的 `CONFIG` | 自检读 `CONFIG GET maxmemory-policy` 失败，只能「跳过」，`noeviction` 一直没人查 | 改读 `INFO memory` 的 `maxmemory_policy` |
| `backup.sh` 用 `cut -d= -f2-` 读 `.env` | 值后面的 `# 注释` 也被当成值：`.env.example` 里备份公钥那一行带注释，照模板填完 `age -r` 收到的是「公钥 + 注释」，备份失败（应用用 python-dotenv，不受影响） | 按 dotenv 的规则去掉「空白 + #」起的注释、首尾空白与引号；替身命令跑整个脚本的测试 |
| 逻辑恢复时手工重建 `geo_app` | 角色是集群级对象，`pg_dump` 不带角色设置；恢复步骤只补了迁移 001 的超时，漏了迁移 017 的 `plan_cache_mode`——恢复后接口第 6 次起又变慢一个数量级 | 恢复步骤补上；自检新增「应用角色设置」，两项缺一项就失败 |
| 收尾反向验证：把 `GEO_DOTENV=none` 的判断改坏，测试照样通过 | 改坏后 `none` 被当成文件名，而 `Path("none")` 恰好也不存在，读不到东西，结果与不读一样——测试分辨不出开关是否生效 | 直接断言测试环境里 `dotenv_path()` 为空；另造一个叫 `none` 的文件再断言不读 |

### 跨境与前端

| 坑 | 后果 | 做法 |
|---|---|---|
| 依赖回调拿结果 | 跨境回调丢失，数据缺口 | 3 分钟轮询是主路径，回调只是加速 |
| LLM 流式调用 | 跨境长连接中断，半截输出 | 一律非流式（《部署与运维方案》§6.4） |
| 一个页面多个串行请求 | 5 × 100ms 起步，首屏 > 3s | 每页一个聚合接口（I-01），计算在后端 |

### 数据与存证

| 坑 | 后果 | 做法 |
|---|---|---|
| `pageScreenshot` 晚点再存 | 180 天后链接失效，证据不可逆丢失 | 结果入库后立即转存 OSS；失败进重试队列 |
| 截图先落本地再上传 | 本地堆积临时文件 | 流式转存，见 §3.6 |
| URL 不规范化就比对 | 同一篇文章因 UTM / 协议 / 短链匹配不上，四象限全错 | `core.urlnorm` 统一处理，单测覆盖典型 case（B-18） |
| 用 `neutral` / 空列表表示「Provider 不支持」 | 下游分不清「没有」和「不支持」，能力降级失效 | 不支持的字段一律 `None`，见 §3.1 |
| 换 Provider 或改判定逻辑不标注 | 两套口径的数据画在一条趋势线上 | 每条 `raw_answer` 记 `provider` + `provider_version`，趋势接口返回断层标记 |

### 安全

| 坑 | 后果 | 做法 |
|---|---|---|
| 客户端接口复用管理端再过滤字段 | 新增字段时漏过滤，成本/配额泄露 | `/api/client/*` 独立实现、独立 schema |
| 跨 workspace 访问返回 403 | 暴露资源存在性，可被枚举 | 统一 404 |
| 回调端点无校验 | 任何人可往库里写脏数据 | 路径密钥 + 幂等 + Nginx 限流 |
| 回调密钥写进日志 | 任何能看日志的人都能伪造回调 | Nginx / uvicorn / Sentry 都不记该路径完整 URL |
| 截图桶公共读 | key 可猜，所有客户截图可被遍历下载 | 私有桶 + 校验权限后签发 10 分钟签名 URL |
| 单日小样本算环比 | 噪声被当成异动，天天误报 | 7 日滚动 + 显著性判定（《技术方案》§9.3） |

---

## 3. 检测 API 接入（模力指数）

接口定义见《技术方案》§6，本节讲实现。

### 3.1 `NormalizedAnswer`

内部标准结构，字段与 `raw_answer` 及其子表一一对应，**不跟随供应商命名**：

```python
@dataclass(frozen=True)
class NormalizedAnswer:
    provider: str
    provider_version: str | None
    provider_subtask_ref: str              # 供应商子任务 ID
    question_id: int
    platform_code: str
    mode: str                              # search / reasoning_search
    region_code: str | None
    answer_text: str | None
    reasoning_text: str | None             # 仅深度思考模式
    search_keywords: list[str] | None
    recommended_questions: list[str] | None
    mention_position: int | None           # None = 未提及
    mention_context: str | None
    sentiment: str | None                  # positive / negative / neutral
    category_ranking: dict | None
    references: list[NormalizedReference] | None    # reference ∪ citation，is_cited 区分
    brand_rankings: list[NormalizedBrandRanking] | None
    keyword_evals: list[NormalizedKeywordEval] | None
    videos: list[NormalizedVideo] | None
    screenshot_url: str | None             # 供应商临时地址，转存 OSS 后不再使用
    share_url: str | None
    cost: Decimal | None
    completed_at: datetime | None
    raw: dict                              # 原始响应，原样写入 raw_response
```

**`None` 与空值的约定**：Provider 不支持的字段（由 `capabilities()` 声明）一律为 `None`；支持但本次没有数据才是空列表 / 无提及。降级逻辑（B-04，用本地 LLM 补算）只对 `None` 生效。

### 3.2 字段映射

| 模力指数字段 | `NormalizedAnswer` | 落库 |
|---|---|---|
| `answerContent` | `answer_text` | `raw_answer.answer_text` |
| `reasoningProcess.content` | `reasoning_text` | `raw_answer.reasoning_text` |
| `searchKeywords` | `search_keywords` | `raw_answer.search_keywords` → 聚合到 `search_keyword_stat` |
| `recommendedQuestions` | `recommended_questions` | `raw_answer.recommended_questions` → 回流 `question_candidate`（B-20） |
| `mentionPosition` / `mentionContext` | `mention_position` / `mention_context` | `raw_answer` 同名列 |
| `sentiment` | `sentiment` | `raw_answer.sentiment` |
| `categoryRanking` | `category_ranking` | `raw_answer.category_ranking` |
| `referenceList` | `references`（`is_cited=False`） | `answer_reference` |
| `citationList` | `references` 中匹配项置 `is_cited=True` | `answer_reference.is_cited` |
| `allRankings` | `brand_rankings` | `answer_brand_ranking`（`is_known_competitor` 由本地 `competitor` 表判定） |
| `competitorRankings` | — | 留在 `raw_response`；接入时核对是否与 `allRankings` 中的已知竞品一致 |
| `keywordEvaluations` | `keyword_evals` | `answer_keyword_eval` |
| `videoList` | `videos` | `answer_video` |
| `goods` | — | 留在 `raw_response`，有电商客户再抽表 |
| `pageScreenshot` | `screenshot_url` | 转存后写 `raw_answer.screenshot_oss_key` |
| `shareUrl` | `share_url` | `raw_answer.share_url` |
| `amount` | `cost` | `raw_answer.cost` + `cost_record.amount` |
| 整个响应 | `raw` | `raw_answer.raw_response` |

> **待核对**：上表字段名来自方案阶段的 API 文档整理。各列表内部的键名（如 `referenceList` 每项的标题/URL/摘要字段）、`probe_ip` 对应的字段，以首次录制的真实响应为准，录制后补全本表。

**reference 与 citation 的合并**：按 `url_normalized` 匹配。《数据库设计》§3.1 假设 `citationList ⊂ referenceList`；若出现 citation 中有、reference 中没有的 URL，**照样入库（`is_cited=True`）并打 warning 日志**——说明子集假设不成立，需要回头修正诊断逻辑。

### 3.3 提交 → 轮询 → 拉取

```
入队（CLI，flock + 数据库咨询锁）
  ├─ 配额闸：本月已用 + 在途 + 本次 > 配额 → 按 workspace.quota_action 处理（C-04）
  └─ 按《数据库设计》§4 规则切批，写 provider_task(status=pending)，投递 Celery
        ↓
提交（Worker）
  ├─ 提交暂停开关（鉴权失效 / 余额不足时打开）→ 开着就跳过，任务留在 pending
  ├─ 认领：pending → submitting（条件 UPDATE），拿不到说明别的 Worker 已在提交
  ├─ 上次提交超时 → 先按 consumerTaskId 查（§3.5）
  ├─ 令牌桶取令牌（Redis，QPS 取 PROVIDER_QPS）；20 秒拿不到 → 退回 pending
  ├─ 调提交接口 → 成功：写 provider_task_id，status=submitted，timeout_at = now + 30min
  └─ 失败：按 §3.4 错误码处理；超时按 §3.5
        ↓
轮询（计划任务每 3 分钟入队，Worker 执行）★ 主路径
  ├─ 先把崩溃遗留的 submitting（>5 分钟）改回 pending + submit_timeout，再（重新）投递到期的 pending
  └─ 扫 submitted/processing/timeout 且 3 分钟未轮询的任务（《数据库设计》§7）→ 查状态
       ├─ 完成 → 逐个子任务拉结果
       ├─ 超过 timeout_at → status=timeout，强制重查一次；仍无结果 → dead + 告警（B-11）
       └─ partial_completed → 拉回已完成子任务；失败子任务记 provider_subtask.error_message，
          计入失败率告警，是否补跑由人工在任务页决定（补跑走手动 -m{n} 规则）
回调（加速路径）
  └─ /hook/mlzs/{secret}：校验 → 写 callback_received_at → 投递「拉结果」任务 → 立即 200
```

**拉结果入库的事务写法**（同时满足"不在外部调用期间持有事务"和"并发不重复入库"）：

```python
result = provider.fetch(ref, batch)                  # ① 事务外：跨境 HTTP，返回 FetchResult(answers, failed)
for answer in result.answers:
    with system_session() as s, s.begin():           # ② 每条结果一个短事务：只做数据库操作
        sub = s.scalar(select(ProviderSubtask)
                       .where(ProviderSubtask.provider_task_id == task_id,
                              ProviderSubtask.question_id == answer.question_id,
                              ProviderSubtask.platform_code == answer.platform_code)
                       .with_for_update())
        if sub.fetched_at is not None:
            continue                                 # 回调和轮询撞车，另一方已入库
        ingest(s, answer)                            # raw_answer + 四张子表 + cost_record
        sub.fetched_at = now()
# ③ 事务外：投递截图转存任务（§3.6）；失败子任务记 error_message；全部子任务有结论后定终态
```

实现见 `app/services/monitoring/polling.py` 的 `fetch_task` 与 `ingest.py` 的 `ingest_answer`。

`uq_answer_subtask` 唯一索引是最后一道兜底：即便锁逻辑写错，重复插入也会报错而不是静默双算。

### 3.4 错误码处理

| 错误码 | 含义 | 自动处理 |
|---|---|---|
| `400001` | 参数校验失败 | **不重试**，status=failed，告警（是代码 bug） |
| `400002` | 超出数量上限 | **不重试**，告警（是切批 bug） |
| `401001` | Token 失效 | 停止该 Provider 全部提交，critical 告警 |
| `500001` | 供应商内部错误 | 指数退避重试（如 1 / 2 / 4 / 8 分钟），超过上限 → dead |
| 余额不足 | 账户余额耗尽 | **立即停止全部提交**，critical 告警（错误码待核对） |
| 网络超时 | 跨境链路 | 不当失败，见 §3.5 |

### 3.5 提交超时：先查后重试（B-13）

跨境调用超时时，请求可能已在供应商侧成功。直接重试 = 重复扣费。

1. 超时后**不立即重试**，`provider_task` 保持 `pending` 并记 `error_code='submit_timeout'`
2. 下一轮轮询时**用同一 `consumerTaskId` 向供应商查询**：查到 → 补记 `provider_task_id`，转 `submitted`；确认不存在 → 用**同一 `consumerTaskId`** 重新提交
3. 若供应商既不支持按 `consumerTaskId` 查询、也不按它去重：超时任务转人工确认，并依赖每日对账发现重复扣费

实现（`app/services/monitoring/submit.py`）：能否查询由 `capabilities().lookup_by_consumer_task_id` 声明；不能查询时任务转 `failed`（`error_code='submit_timeout_unverifiable'`）并告警，人工对照供应商后台确认未扣费后用 `retry-task` 重提。认领后进程崩溃遗留的 `submitting` 同样按提交超时处理。

> **待核对（影响本节方案）**：供应商是否按 `consumerTaskId` 去重、能否按它查询任务、ID 的长度与字符集限制。已列入《总索引》待确认事项。

### 3.6 截图转存（B-17）

- 独立 Celery 任务，**不阻塞结果入库**；失败只影响 `screenshot_oss_key`，由重试任务扫描补传（对应《运维手册》§3.8 的查询）
- 用 httpx 流式读取供应商图片，**分块直接写入 OSS**（SDK 的文件对象/迭代器上传或分片上传），不落本地临时文件
- OSS key 确定性生成，重复上传覆盖同一对象：`screenshots/{workspace_id}/{YYYYMM}/{provider_subtask_id}.{ext}`
- **`raw_answer.screenshot_oss_key` 三种取值**：`NULL` = 待转存（清扫任务只扫这种）；`''` = 供应商本条没给截图，不进转存队列；其余 = 已转存的 OSS key
- 实现：`app/services/monitoring/screenshots.py`；上传走 `app/core/storage.py`（生产 OSS 的 S3 兼容接口，开发与测试写本地目录 `.storage/`）。`sweep-screenshots` 每天补传一次（《部署与运维方案》§8），超过 7 天仍未转存的告警
- **key 可猜，所以 bucket 必须私有**：前端拿到的永远是 API 校验权限后签发的 10 分钟签名 URL，见《技术方案》§5「截图访问控制」

### 3.7 `MockProvider`（B-03）

> **现状（2026-10-12）**：`MockProvider` 已实现为**确定性模拟**（按 `consumerTaskId` + 问题 + 平台哈希出结果，无状态，Worker 重启不丢）并支持全部故障注入；录制回放要等真实 API 接入（§8）后再补。

- **录制**：`python -m app.cli record-fixture --platform doubao --mode search --question "..."` 真实调用一次（花一次钱），脱敏后存入 `tests/fixtures/molizhishu/`
- **回放**：实现完整的 submit / poll / fetch，带可配置延迟和**故障注入**：提交超时、`500001`、partial、回调丢失、重复回调。M1 验收门槛里的「回调全部丢弃仍能拿全结果」就靠它在 CI 里证明
- 建议首批录制：4 个基础平台 × `search` / `reasoning_search` × （提及 / 未提及）各一条，共 16 条

### 3.8 成本记录

- 预估：`services/cost.py` 读 `price_table`（没实测过的平台用基础价并标注），供配置页实时预估（C-03）和入队写 `provider_task.estimated_cost`
- 实际：每条结果的 `amount` 写 `raw_answer.cost` 与 `cost_record`（`source='geo_api'`），按客户 × 日聚合到 `daily_cost_summary`
- 对账：每日 09:00 拉供应商对账汇总，与本地累计比对，差异 > 1% 告警（C-06，`services/finance.py`）。口径：本地按 `run_date` 汇总；单价实测（C-07）产生的费用不计入客户成本，当天对账会多出这部分差异

---

## 4. 大模型接入

### 4.1 网关

所有 LLM 调用只走一个入口：

```python
result = llm.run(task_type="attribution", variables={...},
                       workspace_id=ws, ref=("question", qid))
```

网关内部依次做：

1. **路由**：查 `llm_route_config` 得到 provider / model / fallback / max_tokens / temperature——改模型只改配置（H-14）
2. **取 Prompt**：取该任务启用中的版本；有多个启用版本时按 `ab_weight` 分流（H-15），结果记 `prompt_version`
3. **渲染**：按《Prompt 设计规范》§2.2——必填变量校验、长文本截断并标注、空变量整段省略
4. **调用**：**一律非流式**；超时后重试 1 次，仍失败切 fallback 模型
5. **校验**：分析类任务按 JSON Schema 校验输出；不合格把校验错误附在消息里重试 1 次，仍不合格记 `failed`，**不把半残结果写进业务表**
6. **记账**：每次调用写 `llm_call_log`，成本写 `cost_record`（`source='llm'`），与监测成本进同一成本中心（C-09）

**适配器**（建议）：国内主流模型（DeepSeek、通义千问、豆包、Kimi 等）大多提供 OpenAI 兼容接口，实现一个 `openai_compat` 适配器即可覆盖；境外模型（服务器在新加坡可直连）各写一个原生适配器。

**路由不受境内外限制**：客户资料均为网上公开资料（2026-10-10 决策），各任务按效果和成本选模型即可。这条决策成立的前提是知识库只收录公开资料，见《管理端功能设计》§3.1。

**LLM 单价**：`price_table` 只服务监测 API（`mode` 有 CHECK 约束），LLM 按 token 计价，单价放 `system_setting.llm_prices`（按 provider/model 的每百万 token 输入、输出单价与币种，外币按 `fx` 汇率折成人民币），改价不改代码。迁移 012 写入默认值，**汇率部署时按当日实际修正**。

#### 选型、密钥与默认路由（2026-10-13 决策）

- **两类适配器**（`app/llm/adapters/`）：Claude 走官方 SDK（`anthropic`，锁定发布满两周的 1.9.0）；国内模型走 OpenAI 兼容接口（用已有的 httpx，不加依赖）。兼容接口的地址与密钥都从配置读（`LLM_OPENAI_COMPAT`，JSON：`{"deepseek": {"base_url": "…", "api_key": "…"}}`），**代码里不写死任何厂商地址**
- **Mock 先行**：开发与 CI 用确定性的 Mock 适配器（按任务生成合法输出，可注入超时、无效 JSON、拒答），与 `MockProvider` 同样的思路。`LLM_BACKEND` 非生产默认 `mock`，**生产必须是 `live`**——Mock 的假分析绝不能写进生产的业务表
- **默认路由**（迁移 012 写入 `llm_route_config`，改路由只改配置）：

  | `task_type` | 主模型 | 备用模型 | 参数 |
  |---|---|---|---|
  | `attribution` | `anthropic` / `claude-opus-5-5` | `claude-sonnet-5-5` | `effort: medium`，`max_tokens` 16000 |
  | `suggestion` | `anthropic` / `claude-sonnet-5-5` | `claude-haiku-5-5` | `effort: medium`，`max_tokens` 8000 |
  | `answer_fill` | `anthropic` / `claude-haiku-5-5` | — | `effort: low`，`max_tokens` 4000 |

  先用 Claude 的原因：开发环境的网络策略拦截了国内大模型接口，只有 Anthropic 能直连，交付前能真实跑通整条链路。M4 的文章生成按《Prompt 设计规范》§3.3 仍可路由到国产强模型
- **拒答兜底**：Opus / Sonnet 的请求带服务端 `fallbacks: "default"`（beta `server-side-fallback-2026-07-01`），Haiku 不支持不带；整条链仍拒答（`stop_reason = refusal`）按本次调用失败处理，走网关的备用路由
- **结构化输出**：分析类任务的输出 Schema 是 `app/llm/schemas/` 里的 pydantic 模型。Claude 用 `output_config.format`（生成 JSON Schema 时去掉不支持的长度、数值约束，对象一律 `additionalProperties: false`）；兼容接口用 `response_format: json_object`。两边返回后都在本地用 pydantic 再校验一次，不合格按上面第 5 步处理
- **密钥**：`ANTHROPIC_API_KEY` 与 `LLM_OPENAI_COMPAT` 只放服务器 `.env`（600），不进仓库、不进日志；部署后跑一次 `python -m app.cli llm-smoke` 冒烟（每个已配置路由各调用一次，打印模型、耗时、token 与成本）
- **成本量级**（粗估，5 个客户、核心层 20 题 × 每天、每次输入约 6k token、输出含思考约 2k token，约 3,000 次归因 / 月）：归因用 Opus 约 $190 / 月，用 Sonnet 约 $95 / 月；建议与补算用 Sonnet / Haiku 是零头。上线后按 `llm_call_log` 的真实 token 数校准，觉得贵就把归因路由改到 Sonnet

#### M4 的路由、联网搜索与 embedding（2026-10-15 决策）

- **默认路由**（迁移 013 写入；改路由只改配置）：

  | `task_type` | 主模型 | 备用模型 | 参数 |
  |---|---|---|---|
  | `article_gen` | `anthropic` / `claude-opus-5-5` | `claude-sonnet-5-5` | `effort: medium`，`max_tokens` 16000 |
  | `ai_detect` | `anthropic` / `claude-sonnet-5-5` | `claude-haiku-5-5` | `effort: low`，`max_tokens` 8000 |
  | `expand` | `anthropic` / `claude-sonnet-5-5` | `claude-haiku-5-5` | `effort: low`，`max_tokens` 8000 |
  | `classify` | `anthropic` / `claude-haiku-5-5` | — | `effort: low`，`max_tokens` 4000 |
  | `direction` | `anthropic` / `claude-opus-5-5` | `claude-sonnet-5-5` | `effort: medium`，`max_tokens` 16000，`web_search.max_uses` 5 |

- **文章生成先用 Claude，国产模型走 A/B**：国产模型在开发环境不可达，交付前无法验证效果。`prompt_template` 的版本可以绑定模型（迁移 013 的 `provider` / `model`）：同一份 prompt 复制一版绑到 `LLM_OPENAI_COMPAT` 里配置的国产模型，两版按 `ab_weight` 分流，比较打回率与修改量（H-15），胜出的再改路由。绑定的模型失败照常切路由里的备用模型
- **联网搜索**（方向分析）：路由 `options.web_search.max_uses` 有值时，Claude 适配器带上服务端工具 `web_search_20260209`（Opus 5.5 / Sonnet 5.5 支持动态过滤版本）。联网结果带引用，与结构化输出不能同时用，这个任务不传 Schema 给模型，由 prompt 约束输出、本地 pydantic 校验（《Prompt 设计规范》§3.7）。服务端工具循环到上限返回 `stop_reason = pause_turn` 时，把已有内容原样回传继续（最多续 3 次）。搜索按次计费（每千次 $10），单价在 `llm_prices.tools`，与 token 费用记在同一条调用上。路由改到兼容接口的模型时不联网，结果标注「未联网」
- **Embedding**：网关的 `embed(texts)`，与 `run()` 同样记 `llm_call_log`（`task_type='embed'`）与成本。`EMBEDDING_PROVIDER` 指向 `LLM_OPENAI_COMPAT` 里的一个配置名（地址与密钥复用），`EMBEDDING_MODEL` 默认 `text-embedding-v3`，请求 1024 维。开发与 CI 用 Mock（按字的二元组哈希成确定性向量，相近的文本向量也相近，检索测试有意义）。生产未配置时**不报错**：知识库照常入库切块、`embedding` 留空，RAG 退化为关键词检索，界面标注「未配置向量检索」

#### M5 的路由（2026-10-19）

- **复盘报告**（迁移 015 写入；改路由只改配置）：`report` → `anthropic` / `claude-sonnet-5-5`，备用 `claude-opus-5-5`，`effort: medium`，`max_tokens` 16000。《Prompt 设计规范》§3.8 定的是中端档位；报告是给客户看的，主模型失败时宁可贵一点也要出稿，所以备用用 Opus 而不是 Haiku
- 报告的数字一律来自起草时存下的数据快照（`report.data_snapshot`），模型只写文字；正文里在快照中找不到的数字、出现的工具或模型名称，由代码标给审阅人（§6 M5 第 5 批口径）

### 4.2 任务清单

| `task_type` | 触发时机 | 模型档位 | 输出 | 写入 |
|---|---|---|---|---|
| `attribution` | 每日检测完成后**批量预生成**（仅核心层；每题每天一次，合并当天各平台回答；全平台排第一的跳过） | 中高端 | JSON | `attribution_analysis` |
| `suggestion` | 紧接 attribution | 中端 | JSON | `attribution_analysis.suggestions` |
| `article_gen` | 用户触发，异步 `task_id` | 中文强模型（默认 Opus，国产模型 A/B） | Markdown | `article` |
| `ai_detect` | 文章生成后、改稿后提交审核前**自动跑完** | 便宜 | JSON | `article.ai_score`、`check_report` |
| `expand` | 用户触发，异步 | 便宜快速 | JSON | `question_candidate`（`origin='expand'`，人工采纳后才进 `question`） |
| `classify` | 候选入池后批量 | 便宜 | JSON | `question_candidate.category` / `tier_suggestion`（采纳时作默认值，人工确认后生效） |
| `direction` | 用户触发，异步 | 带联网搜索 | JSON | `direction_analysis`（每次存新版本） |
| `report` | 用户触发，或按客户的报告周期自动起草（M5），异步 | 中端 | Markdown | `report`（`draft`，人工审阅、发布后才对客户可见；定时只起草不推送） |
| `answer_fill` | 入库后，Provider 声明不支持提及 / 情感时（B-04） | 便宜 | JSON | `raw_answer` 判定列，`llm_filled` 记补算了哪些字段 |

**为什么归因要预生成**：运营中心打开时不能等 LLM（E-06）。检测结果全部入库后，由一个汇总任务为当天每个核心层问题生成归因，写入 `attribution_analysis`（`UNIQUE(workspace_id, run_date, question_id)` 保证重跑不重复）。非深度思考模式下没有推理链，归因 `confidence` 应为 `low`（《Prompt 设计规范》§3.1）。

### 4.3 Embedding

- 走 API，**不在本机跑嵌入模型**（2 核 ARM 共享核心，见《部署与运维方案》§1）
- 向量维度必须与 `kb_chunk.embedding vector(1024)` 一致；**换 embedding 模型 = 迁移改维度 + 全量重新嵌入**，选型时一次定好。推荐百炼 `text-embedding-v3`（OpenAI 兼容接口，可指定 1024 维，中文效果好、价格低），2026-10-15 决策；配置见 §4.1
- 每个切块记 `embedding_model`；换了同维度的模型后，检索只用与当前配置一致的向量，`python -m app.cli reembed` 补嵌其余的
- 切分（M4 实现）：按 Markdown 标题与段落切，每块约 500 字（中文按字计，近似 token）、相邻块重叠约 50 字，保留「文档名 › 标题路径」作为上下文，超长段落按句号再切
- 检索：向量余弦距离取前 6 段；未配置 embedding 时按问题与目标词的命中数打分（关键词检索）。数据量小，顺序扫描即可，向量索引的建立时机见《数据库设计》§4 ②

### 4.4 Prompt 的存放：文件与数据库的分工

《Prompt 设计规范》要求 Prompt 进版本库（`app/prompts/v{n}/{task}.md`），《管理端功能设计》§7.5 要求能在线编辑、对比、回滚（`prompt_template` 表）。两者分工如下（M4 第 6 批已实现）：

- **运行时只读数据库**（`prompt_template`），保证在线编辑和 A/B 即时生效
- **版本库里的文件是基线**：`python -m app.cli sync-prompts` 把文件导入为新版本（已存在的 `task_type + version` 跳过，不覆盖）
- 在线编辑（「Prompt 与模型」页）产生新版本行，**不原地修改**，版本号由服务端顺延；`python -m app.cli export-prompts [--task] [--version]` 把还没有文件的版本写回 `app/prompts/{version}/{task}.md`（已有文件不覆盖），在服务器上导出后拷回开发环境、同步《Prompt 设计规范》再提交——CI 校验每个任务最新版本的文件与文档逐字一致，所以只导回 A/B 胜出、准备长期用的版本
- 版本绑定的模型与「改了什么」只存在数据库（及审计日志）里，文件只是 prompt 本身

---

## 5. 测试策略

| 层次 | 范围 | 何时跑 |
|---|---|---|
| 单元测试 | URL 规范化、四象限判定、`consumer_task_id` 生成与切批、实际监测模式判定、成本估算、各指标分子分母与显著性判定（含样本不足、校正覆盖）、`biz_date()` 跨零点、Decimal 解析 | 每次提交 |
| 集成测试 | MockProvider + 真实 PostgreSQL 跑完整管道：入队 → 提交 → 轮询 → 入库 → 截图；故障注入覆盖回调全丢、提交超时、`500001`、partial、重复回调 | 每次提交 |
| 迁移测试 | 空库 `upgrade head` → 权限自检 → `downgrade base` → 再 `upgrade head`（A-02） | 改迁移时 |
| 越权测试 | `scripts/idor_test.py`：客户 A 的 token 遍历全部端点访问 B 的资源（A-10） | 每次部署前，失败即阻断 |
| CI 静态规则 | 供应商字段名不出 `providers/molizhishu/`；禁 `date.today()`；金额不用 float；`client` 不 import `admin`；`system_session` 不出现在 `api/` | 每次提交 |
| 前端 | 重新导出 OpenAPI 并生成类型，与仓库里的不一致即失败（改了接口忘了重新生成）；`vue-tsc` 类型检查；生产构建 | 每次提交 |
| 界面验收 | `scripts/seed_demo.py` 造数据，Playwright 逐页截图（明暗两套、手机宽度），检查控制台错误、失败请求、横向溢出；生产构建在 CSP 下再走一遍 | 改界面时 |

**部署前钩子**：`scripts/check_privileges.sql` → `scripts/idor_test.py`，任一失败中止发布（《运维手册》§4.1）。

---

## 6. 里程碑

| 里程碑 | 周期 | 主要需求 | 退出标准 |
|---|---|---|---|
| **M0 基础设施** | 1 周 | A-01 – A-16、H-06 | 见下方 M0 清单全部完成 |
| **M1 数据管道** ⚠️ | 2–3 周 | B-01 – B-03、B-05 – B-18、B-21、B-22、C-01 – C-07、H-07 – H-09 | 《功能需求清单》§J 的 M1 门槛全部通过 |
| **M2 MVP 交付面** | 2–3 周 | D-01、D-04 – D-06、D-12、B-19、E-01 – E-03、E-11、E-14、F-18、H-01、H-02 | 跨客户总览、看板、四象限、检索词图谱可用，首屏 < 3s（I-01） |
| **★ MVP 线** | 第 5–7 周 | 范围见《功能需求清单》§K | §J 全部通过（含「正式承接客户前追加」）→ **接第一个付费客户** |
| M3 运营价值层 | 3 周 | B-04、B-20、C-08、C-09、D-02、D-03、D-07 – D-09、D-11、E-04 – E-10、E-12、E-13、E-15、H-10 – H-12、H-18、H-19 | 运营中心每条建议都有一键动作（E-07）；MVP 中简化的 H-07 / H-08 / E-02 / E-14 补齐界面 |
| M4 内容闭环 | 3–4 周 | F-01 – F-16、H-13 – H-17 | 发布后自动进追踪，无人工填链接（F-14）。**此阶段最容易超期** |
| M5 交付层 | 2 周 | G-01 – G-07、H-03、H-05 | 客户视图零泄露（G-04），告警链路实测有效 |
| M6 数据生命周期与合规 | 1–2 周 | H-04、H-20 | 客户数据删除后活跃库与文件存储零残留；导出包只含客户该拿到的数据 |
| M7 上线就绪 | 1–2 周 | I-01、I-04、I-08 的实测；《运维手册》§4 部署流程 | 部署脚本失败即停、退回原版本；上线前自检拦得住坏配置；首次部署手册覆盖 M0 – M6 全部服务器操作；上限规模下首屏有实测数字 |

合计仍为 13–16 周（按每天 4–6 小时估），与《总索引》一致，**MVP 落在第 5–7 周**。P3 中的 H-04、H-20 在 M6；D-10 依赖模力指数的真实返回（B-02），F-17 要先定平台与凭据，按客户需要再排。M7 不加业务功能，只做上线前的准备。

**真实客户验证与 M2 并行**：M1 完成后立即用一个真实客户开跑检测（这段时间用 SQL 看数据），M2 做界面的同时攒下两周真实数据，拿到单价实测、提及判定准确率、回调丢失率、真实月成本四个数字。如果单价和预期差一倍，在 MVP 前就要重算分层策略（《总索引》风险提示）。

### M0 清单（按顺序）

> 2026-10-12：代码部分已完成并通过测试（49 个测试，含迁移往返、权限自检、越权测试的反向验证）；
> 标「服务器」的项需要在甲骨文服务器上操作。

- [ ] **服务器**：PostgreSQL 容器起好并完成五项验证（《部署与运维方案》§4.4；compose 文件见 `deploy/docker-compose.yml`）
- [ ] **服务器**：Redis 按《部署与运维方案》§7 配置（`127.0.0.1`、密码、DB 0 `noeviction`）
- [x] 项目骨架：FastAPI + Celery（gevent）+ 配置校验 + 结构化日志 + Sentry
- [x] Alembic 001–011 空库跑通 → 权限自检通过 → 可完整回滚（A-02）；迁移与《数据库设计》一致性进 CI
- [x] `geo_app` 设 `idle_in_transaction_session_timeout = '60s'`（001 迁移内）
- [x] 认证：登录 / 刷新 / 登出 / 邀请 / owner 强制 MFA + 恢复码 / 失败锁定（A-04 – A-07）；`create-owner` 引导首个账号、`reset-mfa` 可用（§1.5）
- [x] 作用域会话 + 租户上下文注入 + RLS；越权测试进 CI（A-08 – A-10）
- [x] 审计日志写入覆盖登录、登出、失败、锁定、邀请、MFA、强制下线、客户数据访问（A-11）
- [x] 备份脚本（加密 + 上传 + 心跳）已实测；**服务器**：配置备份 bucket（只写子账号 + WORM）、宝塔计划任务，并**用离线私钥完成一次恢复演练**（A-13，《运维手册》§5.2）
- [x] 外部心跳已接入 CLI 与备份脚本；**服务器**：在心跳服务里建好各任务并停掉一个验证告警（A-15）
- [x] `async_job` 与清扫任务就位（A-16）
- [x] gevent 100 并发压测：驱动协作、连接数在预算内（I-03）；**服务器**：ARM 上复测一次

### M1 清单

> 2026-10-12：除 B-02 外代码部分已完成并通过测试（共 96 个，其中管道端到端与故障注入 19 个）。另用真实 gevent Worker + Redis + CLI 跑通一轮：入队 → 提交 → 轮询 → 拉取，12 条结果入库、成本 1.08 元、12 张截图转存，Worker 无报错。
> **B-02 被阻塞**：开发环境的网络策略拦截了供应商文档与接口域名，拿不到真实接口格式，没有凭空编写适配层，见 §8。

- [x] B-01 Provider 抽象：下游只依赖 `NormalizedAnswer`；供应商字段名（含注释）出 `providers/molizhishu/` 即 CI 失败
- [ ] **B-02 `MolizhishuProvider`**：阻塞，需要 API 文档或放开网络（§8）
- [x] B-03 `MockProvider`：确定性模拟 + 故障注入（提交错误序列、超时但已受理、强制轮询状态、部分平台失败、余额）；录制回放待 B-02
- [x] B-05 – B-08 分层调度、切批、确定性 `consumer_task_id`（手动补跑 `-m{n}`）、`flock` + 数据库咨询锁
- [x] B-09 – B-11 轮询主路径、回调端点（路径密钥、支持轮换、只投递不拉取）、状态机与超时兜底；「回调全部丢弃仍拿全结果」已有测试
- [x] B-12 – B-14 错误码分类、提交超时先查后重试、提交认领防重复、令牌桶（Redis 多进程共享）
- [x] B-15 – B-18 标准结构入库（四张子表 + 成本）、分区写入、截图流式转存、URL 规范化与短链解析；§3.2 映射待真实响应核对
- [x] B-21、B-22 知识库基础（品牌 / 别名 / 竞品 / 自有域名）、问题 CRUD + CSV 全有或全无导入 + 批量改层、监测配置与实际监测模式
- [x] C-01 – C-07 成本逐条记录与按日聚合、实时预估（无成本权限时隐藏金额）、配额闸、余额闸（归零暂停、充值后自动恢复）、对账、单价实测 CLI
- [x] H-07 – H-09（MVP 形态）：手动入队 `enqueue --manual` 与 `POST .../monitor/run-now`、`retry-task`、`resume-submission`；pending 超时走告警；今日概况与队列积压用《运维手册》§1 / §3.1 的查询，界面 M3 补
- [ ] **服务器**：首次部署实测 OSS 上传与签名 URL（《部署与运维方案》§9）
- [ ] 真实客户跑满两周，逐条通过《功能需求清单》§J 的 M1 门槛

### M2 清单

> 2026-10-13：代码部分完成（后端 130 个测试；前端类型检查与构建进 CI；用演示数据在浏览器里逐页验收过，明暗两套与手机宽度均无报错、无横向溢出）。
> 演示数据下各聚合接口服务端耗时 15–86 ms；跨客户总览约每个客户 40 ms，15 个客户约 0.6 秒。前端主包 44 KB（gzip），每页 1–4 KB。

- [x] H-01 / H-02 客户列表、状态机（试用 → 正式 → 暂停 → 已终止 → 已归档，非法流转 409）、单页新建（套餐、配额、服务费、服务期），变更全部写审计
- [x] B-19 信源三色：登记文章链接 → 自有域名（可限定账号路径）→ 竞品域名 → 第三方；清单一变就重算历史
- [x] F-18 外部已发布文章登记（拒绝短链与无时区的发布时间，规范化后去重），登记即进入引用追踪
- [x] D-04 指标看板：每个比率带分子分母与显著性环比，按平台 / 层级拆分，对照组单列为基线，完成率 < 90% 标不完整
- [x] D-05 问答明细：筛选（平台、层级、是否提及、四象限）+ 详情（原文高亮、信源三色与象限、证据链、截图签名链接）
- [x] D-06 趋势：四种指标一次返回、7 日滚动为主线、标注不完整日期与换 Provider 的断层
- [x] D-01 跨客户总览：健康状态（绿 / 黄 / 红及原因）、显著异动 TOP5、待办、成本概览（只给 owner）
- [x] D-12 空态 / 加载态：骨架、3 秒慢网提示、错误重试、刷新保留旧内容
- [x] E-01 四象限（整体 / 平台 / 问题）、E-02 检索词频排行与平台改写对比、E-03 覆盖缺口清单、E-11 作品引用追踪（被引率、收录滞后期、按平台、目标问题象限）
- [x] E-14 人工校正：详情页改判、随机抽检队列、按平台 × 字段的准确率；「确认无误」也计入准确率
- [x] 前端：登录（MFA / 恢复码 / owner 首次绑定）、全局条、上述全部页面、知识库与问题配置基础表单
- [ ] **服务器**：Nginx 托管 `web/dist` 并配好缓存与安全头（《部署与运维方案》§10.1）

### M3 拆分与口径

> 2026-10-13 开工。按是否依赖大模型分批，每批单独提交、推送，CI 全绿再进下一批。不依赖大模型的批次先做；网关先用 Mock 跑通，真实调用部署后在服务器上冒烟（§4.1）。

**三个口径（2026-10-13 确认）**

1. **一键动作 = 建「内容任务」**。文章生成在 M4，M3 的「生成改写版 / 强化版 / 应对内容 / 新内容」先建一条内容任务：`article` 行，`status='draft'`、正文为空，带 `source_type`、`source_ref`（诊断结论、平台、负面词、相关信源）、`target_question_id`、`target_keywords`。M4 直接在这条任务上生成正文。「查看检索词」这类动作直接跳转并带好筛选条件。同一建议重复点击返回已有任务，不重复建
2. **建议 = 规则兜底 + 大模型补强**。规则按《管理端功能设计》§4.3 的诊断表生成，每条都对应一个系统能执行的动作，零成本、始终存在；大模型（`suggestion`）只能改写文字或补充建议，动作必须在允许清单里（《Prompt 设计规范》§3.2），不在清单里的丢弃。大模型没配置或调用失败时，运营中心照样可用
3. **归因的粒度**。只做核心层，每个问题每天一次调用，把当天各平台的回答合在一起分析；当天所有平台都把本品排第一的问题跳过（记 `skipped`，省钱）。检测完成后自动预生成，重跑幂等（`UNIQUE(workspace_id, run_date, question_id)`）

| 批次 | 需求 | 依赖大模型 |
|---|---|---|
| 1 监测分析补全 | D-08、D-09、E-04、E-10、B-20、E-12、E-13、D-07 | 否 |
| 2 运营中心（规则部分） | E-05、E-07、E-08、E-09、D-02、D-03；E-03 的「一键建选题」改为建内容任务，随本批上线 | 否 |
| 3 大模型网关 | §4.1 全部、C-09 | Mock 先行 |
| 4 大模型功能 | E-06 归因、建议补强、B-04 能力降级 | 是 |
| 5 系统管理（仅 owner） | H-07 – H-12、H-18、H-19、C-08 | 否 |
| 6 补齐 MVP 简化项 | E-02（词云、改写模式）、E-14（快捷键、跨客户队列）、E-15、D-11 | 否 |
| 7 收尾 | 文档回写、界面逐页验收、关键防线反向验证 | — |

### M3 清单

- [x] 迁移 012：归因状态与结构化结果、候选池来源平台、`raw_answer.llm_filled`、路由参数、异步任务类型、默认路由与 LLM 单价（《数据库设计》§4 ⑨）
- [x] D-08 竞品排名 + 正负面关键词标签；D-09 视频统计 + 结论式提示
- [x] E-04 信源平台权重表（AI 平台 × 信源域名，引用率带 x/n）
- [x] E-10 竞品自动发现（`allRankings` 里没登记过的品牌）+ 确认 / 忽略；确认后重算历史排名的竞品标记
- [x] B-20 推荐追问回流候选池（入库时回流、`backfill-candidates` 历史回填、采纳 / 拒绝）
- [x] E-12 收录滞后期按平台汇总；E-13 Before/After + 对照组基线扣除 + 置信度标注
- [x] D-07 断层标注补「口径变更」（owner 在「数据源与单价」页登记）与「本地模型补算」两类
- [x] E-05 运营中心每日列表与规则摘要；E-08 证据链；E-07 每条建议带一键动作（内容任务或跳转）；E-09 负面词一键转内容任务；内容任务列表；E-03 缺口「建选题」改为建内容任务
- [x] D-02 异动一键跳运营中心；D-03 客户概览 + 七步引导
- [x] 大模型网关（§4.1）+ Mock + `sync-prompts` / `llm-smoke`；C-09 LLM 成本进成本中心（`cost_record` 与日汇总的 `source='llm'`）
- [x] E-06 归因预生成（核心层全部收尾后自动触发 + 每日兜底 + 单问题手动重新生成）+ 大模型补强建议（逐条校验后与规则建议合并）；B-04 能力降级（Mock 的「能力缺失」模式验证，补算后在趋势图标断层）
- [x] H-07 / H-08 / H-09 任务与队列界面（今日概况、失败任务单条 / 批量重试、pending 超时、手动入队）；H-10 告警规则与记录（全局 + 客户覆盖、阈值按类型校验、停用即不推送）+ 指标类告警每日评估（`evaluate-alerts`）；H-11 数据源与能力矩阵、单价表、单价实测入口（异步）；H-12 口径变更登记；H-18 系统健康；H-19 字典维护；C-08 成本 / 服务费占比；大模型路由（只读）与用量
- [x] E-02 词云与改写模式分析（各平台检索词的修饰模式占比 x/n、规则结论、每个问题的跨平台重合度）；E-14 一屏校正 + 快捷键、跨客户校正队列；E-15 准确率趋势（按平台 × 周，供应商判定与本地补算分开）；D-11 图表导出 PNG（主要图表卡片，底部带品牌 · 图表名 · 导出时间）

### M4 拆分与口径

> 2026-10-15 开工。按依赖顺序分 8 批，每批单独提交、推送，CI 全绿再进下一批。大模型功能照旧 Mock 先行，真实调用部署后在服务器上冒烟。

**六个口径（2026-10-15 确认）**

1. **文章生成默认 Claude Opus 5.5**（备用 Sonnet 5.5）。国产模型保留路由切换，按 prompt 版本绑定模型做 A/B（§4.1）
2. **Embedding 走网关 `embed()`**：开发与 CI 用 Mock；生产用 OpenAI 兼容的 embedding 接口（推荐百炼 `text-embedding-v3`，1024 维），密钥只放服务器 `.env`；未配置时 RAG 退化为关键词检索，功能不断
3. **发布 = 半自动**（F-17 平台适配器是 P3）：日历排期 + 节奏限流（前端即时提示、后端强校验）+ 到期提醒 + 一键复制（Markdown / 纯文本 / 公众号 HTML）+ **回填发布链接即完成发布，同时自动登记 `article_url` 进引用追踪**。退出标准「无人工填链接」的落法：发布动作本身就是登记，不存在单独去追踪页「填链接」的环节；漏回填的排期在到期后持续提醒、进总览待办
4. **配图（F-06）**：模型在正文里标出配图位与画面描述，人工上传图片；AI 生图不做
5. **方向分析（F-02）用 Claude 联网搜索**，每次最多搜 5 次
6. **语义扩展的结果进候选池**，与推荐追问同一套采纳 / 拒绝，人工勾选才进监测（扩出来的问题直接监测就是直接花钱）

| 批次 | 需求 | 依赖大模型 |
|---|---|---|
| 0 文档先行 | 迁移 013、五份 prompt 基线、各文档的 M4 口径 | — |
| 1 知识库与品牌口径 | F-01（上传 / 链接 / 手填 → 抽取 → 切分 → 嵌入）、品牌口径与禁用语、RAG 检索、`embed()` | Mock 先行 |
| 2 词库 | F-02 方向分析 + 一键转核心词、核心词管理、F-03 语义扩展、F-04 相似度去重、候选分类 | 是 |
| 3 文章生成 | F-05（四种入口都带上下文）、F-06 配图位与上传、F-07 Word 导出 | 是 |
| 4 审核 | F-08 自动检测、F-09 三栏工作台、F-10 打回必选原因、F-11 修改留痕与打回原因分布 | 部分 |
| 5 发布与闭环 | F-12 排期日历、F-13 节奏限流、F-14 发布即进追踪、F-15 半自动发布（复制 + 回填）、到期提醒 | 否 |
| 6 文章库与 Prompt / 模型管理 | F-16 按效果排序、H-13 版本编辑 / 对比 / 回滚、H-14 路由配置、H-15 A/B | 否 |
| 7 运维界面与收尾 | H-16 分区管理、H-17 备份状态与恢复演练记录、文档回写、逐页验收、关键防线反向验证 | — |

**第 5 批（发布）实现口径（2026-10-16）**：

- **一篇文章可以排到多个账号**（一个账号一条有效排期）。文章状态跟着排期走：有排期 → `scheduled`；任一排期回填链接 → `published`；排期全取消 → 退回 `approved`
- **节奏限流按账号算**：同一业务日（北京时间）的有效排期（待发布 + 已发布）不超过 `daily_limit`；与同账号任何一条有效排期的间隔不小于 `min_interval_minutes`。已发布的按实际发布时间算，待发布的按排期时间算。新建、改期都校验；`validate` 只校验不写入，返回冲突的排期，前端选时间时即时提示
- **回填链接即完成发布**：链接规范化后写 `article_url`（带账号与平台），同一事务里重算该品牌历史信源（B-19），之后与 F-18 登记的文章走同一套引用追踪；短链拒绝；链接已登记过（含 F-18 外部登记）409；发布时间默认现在，不能晚于现在
- **到期提醒**：`publish-reminders` 每 10 分钟，走告警渠道（企微 / 飞书）；到点推一次，过点 24 小时仍未回填再推一次（只用 `reminded_at` 一列，见《数据库设计》§4 ⑩）。总览待办新增：待审核、待排期（审核通过还没排）、过点 24 小时未回填
- **权限**：排期与回填用 `SCHEDULE_PUBLISH`（owner、operator）；审核员与客户看不到发布页
- **不能排到过去**（容忍 10 分钟）；已经在平台上发了才想起来排期的，排到现在再立即回填

**第 6 批（文章库与 Prompt / 模型管理）实现口径（2026-10-16）**：

- **F-16 按效果排序**：先比近 30 天被引次数，再比带来的提及变化（发文前 7 天 vs 后 14 天、扣除对照组，即 E-13 的净变化），再比收录滞后期（短的在前）；一篇排到多个账号时被引次数相加、滞后期取最短。「所属象限」取这篇文章到过的最好象限：被引且带出品牌 > 被引未带品牌 > 被搜到未被引 > 没被搜到。只排系统内的文章，外部登记的在作品引用追踪里看
- **H-13 在线编辑 = 新建版本**：版本号由服务端顺延（`v{n+1}`，改写 front matter 的 `version` 行），任务名不能改，变量声明照常校验；新版本默认不启用。同一任务至少保留一个启用版本；「只用这一版」= 回滚（启用它、权重 100，停用其余）。两版逐行对比。所有变更写审计日志
- **H-14 路由可改**：主 / 备模型、输出上限、temperature、参数（如联网搜索次数）。模型必须在单价表里有价（否则成本中心记不了账）；生产环境还要求 provider 已接入（`anthropic` 或 `LLM_OPENAI_COMPAT` 里配了地址）。单价表在同一页可补（按 `provider/model` 新增或改价）
- **H-15 A/B**：prompt 版本可绑定 provider / model（同样要求有价）；网关按 `ab_weight` 抽中版本后，绑定了模型就用它作主模型，备用模型仍按路由。版本列表给出各版本的打回率 x/n 与平均修改量（文章生成，跨全部客户），以及近 30 天的调用数、失败数、平均成本（全部任务）；审核样本少于 20 次只作参考

**第 7 批（运维界面）实现口径（2026-10-18）**：

- **H-16 分区**：8 张分区父表各自已建到哪个月、往后还有几个月（不足下个月标红：当天写入会全部失败；只剩下个月标黄）、各子分区的行数估计与大小。**同页做权限自检**：任一子分区对 `geo_app` 有权限即标红（直查子分区会绕过 RLS、能删审计日志，§2 数据库踩坑）。「补建未来分区」用迁移角色调用 `create_monthly_partitions()`（与 `create-partitions` 同一条路径，幂等，写审计日志）；归档旧分区按《运维手册》手工做，不做成按钮
- **H-17 备份**：`backup.sh` 跑完调用 `record-backup` 写一条 `backup_record`（成功带文件名与大小，失败带出错的步骤；写记录失败不影响备份，外部心跳仍是兜底），失败触发 `backup_failed` 告警。页面显示最近的备份、连续失败次数、距上次成功的小时数（超过 26 小时标黄、超过 50 小时标红）；恢复演练由 owner 登记（结果、用的哪份备份、行数核对与权限自检、耗时、备注），距上次成功演练超过 35 天标黄（每月一次）

### M4 清单

- [x] 迁移 013：知识库与切块补列、方向分析依据、问题分类、候选池接入语义扩展、文章生成与检测列、修改快照、排期补列与唯一约束、prompt 版本绑定模型、异步任务类型、`backup_record`；M4 默认路由与联网搜索 / embedding 单价（《数据库设计》§4 ⑩）
- [x] 五份 prompt 基线：`article_gen`、`ai_detect`、`expand`、`classify`、`direction`（《Prompt 设计规范》§3.3 – §3.7，与文档逐字一致）
- [x] F-01 知识库：上传（txt / md / docx / pdf）、链接抓取（防 SSRF：只连校验过的公网 IP、每一跳重新校验）、手填 → 抽取纯文本 → 切分 → 嵌入（异步 `kb_ingest`）；同一份资料不重复入库；上传处提示「只收录网上可公开获取的资料」；品牌口径与禁用语；`embed()` 与 Mock 向量、向量 / 关键词两种检索与试检索；`reembed` 补嵌、`llm-smoke` 含 embedding
- [x] F-02 方向分析（联网搜索、`pause_turn` 续写、搜索按次计费、每次存新版本、可看历史版本）+ 勾选核心词一键转进词库（已有的跳过）；核心词管理（衍生问题数、待处理候选数、分类）；同一对象上还在跑的同类任务不重复创建（409）
- [x] F-03 语义扩展进候选池（`origin='expand'`，带核心词与分类；没登记竞品时丢弃竞品对比类）；F-04 相似度去重（入池前与已有问题、候选、同批去重，门槛 0.6 自动丢弃；已有问题之间按 0.5 给合并建议，人工确认合并；候选列表标出相近的已有问题）；候选分类与层级建议（采纳时作默认层级）、批量采纳 / 拒绝
- [x] F-05 文章生成：四种入口（运营建议 / 检索词缺口 / 负面词 / 手动）都带上下文（目标问题、近 30 天检索词、知识库片段、口径与禁用语、平台写法、诊断结论或要覆盖的认知）；在已有内容任务上直接生成；prompt 版本与模型记在文章上；输出不合格（没标题、不到目标字数一半）不写入；模型初稿写 `generated` 留痕
- [x] F-06 配图位（模型标出，统一编号）+ 上传（jpg / png / webp ≤ 5 MB，按文件头判断类型）；F-07 Word 导出（已上传的配图嵌进去，损坏的图片写提示不让整篇失败）+ 一键复制 Markdown / 纯文本 / 公众号 HTML；文章编辑页（改稿留痕、备选标题、上下文、预览、修改记录）
- [x] F-08 审核前自动检测（异步 `article_check`，生成完成后自动跑一次）：AI 味（模型给五个维度，代码截断求和，证据在正文里找不到的丢弃）、查重（8 字滑窗覆盖率：与本品牌其他文章 > 30% 注意、> 50% 风险；与知识库原文 > 60% 注意）、敏感词（品牌禁用语记风险，系统极限 / 功效用语记注意）、口径（必须包含的说法、品牌名出现次数）；结果绑定标题 + 正文的哈希，改稿即失效，四项没跑完或改过稿都不能提交、也不能通过
- [x] F-09 审核工作台三栏（左：稿件，审核员可直接改；中：上下文与配图；右：检测结果与结论）；F-10 打回必选五类原因（可附说明），打回后回到运营手里；F-11 每次审核决定写一条 `article_review`（原因、prompt 版本、模型、模型初稿之后累计的人工增删字数）；审核页的打回原因分布与按 prompt 版本 × 模型的打回率 x/n、平均修改量（迁移 014）
- [x] F-12 排期日历（按月、周一开头，手机上换成按天的列表；点排期就地复制、回填、改期、取消）；F-13 节奏限流（同一业务日的日上限 + 与同账号任一有效排期的最小间隔，跨天也算；新建与改期时前端 300 ms 防抖预检、后端强校验，冲突的排期写清楚）；发布账号管理（限流可就地改、停用）
- [x] F-14 / F-15 半自动发布：一键复制三种格式、回填链接即完成发布并在同一事务里登记 `article_url`（带账号与平台）、重算历史信源；`publish-reminders` 到点推一次、过点 24 小时再推一次（条件 UPDATE 认领，重叠执行也不重复推）；总览待办加待审核、待排期、未回填链接；文章页「去排期」
- [x] F-16 文章库按效果排序：文章页「按效果（已发布）」，近 30 天被引次数 → 带来的提及变化（E-13 扣除对照组的净变化，带置信度）→ 收录滞后期；一篇多个链接时相加 / 取最短；到过的最好象限
- [x] H-13 Prompt 版本管理：在线编辑出新版本（服务端顺延版本号、校验 front matter 与变量）、两版逐行对比、「只用这一版」回滚、`export-prompts` 导回版本库；H-14 路由可改（主 / 备模型、输出上限、temperature、思考深浅、联网搜索次数；模型须有价，生产须已接入）与模型单价补录；H-15 A/B：多版按权重分流、版本可绑定模型，列表给打回率 x/n、平均修改量（样本少于 20 只作参考）与近 30 天调用、失败、平均成本。全部改动写审计日志；新页面「Prompt 与模型」（仅 owner），系统健康页不再重复路由表
- [x] H-16 分区管理界面（已建到哪个月、子分区大小、**子分区权限自检**，补建未来分区走迁移角色）；H-17 备份状态与恢复演练记录（`backup.sh` 跑完调用 `record-backup`，成功带文件与大小、失败带步骤并告警，正常与失败路径已用桩命令实测；演练在管理端登记）。新页面「备份与分区」（仅 owner）
- [x] 收尾：文档回写（含 §1.1 目录树）；37 个页面明 / 暗 / 手机三套截图验收，无控制台错误、无失败请求、无横向溢出；关键防线反向验证（SSRF、入池去重、已提交不可改、新租户表 RLS、后端节奏限流、回填即登记 `article_url`、版本绑定模型、效果排序、子分区权限自检、CLI 帮助）

### M5 拆分与口径

> 2026-10-19 开工。按依赖顺序分 8 批，每批单独提交、推送，CI 全绿再进下一批。退出标准：**客户视图零泄露（G-04），告警链路实测有效**。大模型功能（复盘报告起草）照旧 Mock 先行。

**开工前读代码发现的三处缺口（M5 先补）**

1. **客户账号能调管理端接口**：权限矩阵给了 `client` 角色 `VIEW_MONITOR`，`workspace_access` 不区分账号类型，客户账号能访问 `/api/admin/workspaces/{自己的客户}/...` 下的看板、问答明细等管理端数据。MVP 不开客户登录，生产上没有影响；第一个客户账号开出来之前必须关掉（第 1 批）
2. **告警推送失败会被记成成功**：只看 HTTP 状态码，而企业微信、飞书的 webhook 出错时照样返回 200，错误码在返回体里（`errcode` / `code`）；飞书机器人的签名校验不支持；告警规则里能选 `email` 渠道，但没有实现（第 2 批）
3. **账号类型可能混用**：已有账号接受邀请时不校验内部 / 客户类型，客户账号接了一封内部邀请就拿到 operator 角色（第 1 批）

**七个口径（2026-10-19 确认）**

1. **PDF 走浏览器打印**：在线预览页带打印样式，「下载 PDF」由浏览器另存；服务端只生成 PPTX（`python-pptx`，原生图表、可编辑）。不往服务器装中文字体或 LibreOffice
2. **定时只起草，发布才推送**：AI 起草的报告不直接发客户（《Prompt 设计规范》§3.8）。按客户的报告周期（每周 / 每月）自动起草并提醒你审阅；你发布之后才推到客户的企业微信 / 飞书 / 邮件。推送内容只有标题、摘要和客户端登录链接，**不带附件、不带免登录链接**
3. **账号**：一个客户账号只绑一个客户；同一个邮箱不能既是内部账号又是客户账号（类型不互转）；客户账号访问 `/api/admin/*`、`/api/system/*` 一律 403
4. **客户视图的范围按《API 接口规范》§9**：概览、看板、趋势、问答明细与证据链、竞品排名、自己已发布文章的效果、已发布的报告。检索词图谱不开放，问答明细也不给检索词与原始响应（检索词是核心差异化）
5. **服务期过期后不自动暂停**：试用 / 正式状态下过了服务期，每天提醒，直到你改状态；已终止、已归档的客户不再提醒。自动停掉付费客户的监测，比多烧几天检测费更伤
6. **白标**：全局「交付品牌」（你的公司名 + logo，owner 设置）+ 按客户覆盖；客户端、报告、导出的图表不出现系统名、数据供应商与模型名称
7. **导出限额**：owner 不限，operator 每个业务日 50 次，客户 20 次（`system_setting.export_limits` 可改）。限的是服务端产出的导出（报告下载、Word 导出、审计日志导出）；图表 PNG 在浏览器里生成、数据本来就在页面上，只加白标不限流

| 批次 | 需求 | 依赖大模型 |
|---|---|---|
| 0 文档先行 | 迁移 015、复盘报告 prompt v1 基线、各文档的 M5 口径 | — |
| 1 账号分列与访问边界 | H-05；缺口 1、3 | 否 |
| 2 告警链路 | 缺口 2、邮件渠道、测试告警、推送失败重推、端到端实测；H-03 | 否 |
| 3 客户只读视图（后端） | G-03、G-04（零泄露三道测试） | 否 |
| 4 客户视图（前端）与白标 | G-03 前端、G-07 | 否 |
| 5 复盘报告 | G-01、G-02 | 是（Mock 先行） |
| 6 导出限流与定时推送 | G-05、G-06 | 否 |
| 7 收尾 | 文档回写、逐页验收、关键防线反向验证、退出标准逐项核对 | — |

**零泄露怎么验（G-04）**：三道测试都进 CI，都做反向验证（改坏代码后确认测试失败）

1. **静态**：从 OpenAPI 取 `/api/client/*` 全部响应模型的字段名（递归展开引用），对照禁用词表（成本、金额、单价、配额、provider、model、prompt、token、原始响应、检索词、供应商任务号等），命中即失败
2. **动态（金丝雀）**：造两个客户，在 B 客户的全部数据、A 客户的未发布文章与草稿报告、成本记录、供应商任务号里埋独特字符串，用 A 的客户账号遍历全部 `/api/client/*` 端点（含下载的 PPTX 解包后的文本），返回里出现任一金丝雀即失败
3. **访问边界**：客户账号遍历全部 `/api/admin/*`、`/api/system/*` 路由（从 OpenAPI 自动枚举，与越权测试同一套），一律 403 / 404；`app/api/client/` 不得 import `app/api/admin/`、不得用 `system_session()`（`check_code_rules.py`）

**告警链路「实测有效」怎么验**：开发环境用本地 HTTP 桩接收真实请求（不 mock httpx），用 Mock 数据源的故障注入触发余额耗尽、供应商侧任务失败、pending 超时三类告警，断言桩收到消息、告警记录为成功；桩返回错误码时记录必须是失败（反向验证）。生产上的实测由你在服务器上做：`python -m app.cli alert-test` 逐个渠道发测试消息；停掉一个计划任务，确认外部心跳服务告警。逐项清单写进《运维手册》

**第 1 批（账号分列与访问边界）实现口径（2026-10-19）**：

- **客户账号挡在管理端之外**：`/api/admin` 整个路由挂一个「必须是内部账号」的依赖，先于端点自己的依赖执行，客户账号一律 403（不论路径里是不是自己的客户、资源存不存在，统一 403，不泄露存在性）；`/api/system` 本来就只给 owner。`/api/auth/*` 照常可用（登录、改密码、`me`）
- **账号类型不互转**：邀请时与接受时各校验一次——邮箱已是内部账号却收到客户邀请、或反过来，409 `USER_TYPE_MISMATCH`；客户账号已绑定别的客户，409 `CLIENT_ALREADY_BOUND`（数据库的部分唯一索引兜底）。同一邮箱、同一角色、同一客户重发邀请时，旧的未接受链接自动作废，只有最新一封有效
- **用户管理只给 owner**（「用户与权限」页，内部 / 客户分两栏，避免误把客户账号提权）：
  - 停用 / 启用：停用即吊销全部会话（下一个请求 401）；不能停用自己——发起操作的 owner 始终可用，系统里就总留着一个 owner
  - 内部账号的角色：只能增删某个客户下的 operator / reviewer；owner 只能经邀请或 `create-owner` 产生，这里不能授予也不能撤销
  - 客户账号：可以解除与客户的绑定（解除后该账号看不到任何数据）；不能直接改绑——要换客户先解除再重新邀请
  - 待接受的邀请：列表与撤销（撤销后链接立即失效；已接受的不能撤销，409）
  - 角色与绑定的变化下一个请求就生效（每个请求都从库里读角色，§1.3），全部写审计日志（`permission_change`）
- **前端**：客户账号登录后暂时停在「客户视图即将开放」提示页（第 4 批换成客户视图），不进管理端路由

**第 2 批（告警链路与服务期提醒）实现口径（2026-10-19）**：

- **推送成败按返回体判定**：企业微信 `errcode == 0`，飞书 `code == 0`（旧版接口 `StatusCode == 0`）才算成功；HTTP 非 2xx、返回不是 JSON、超时都算失败。每个渠道记 `{ok, status, errcode, errmsg}` 或 `{ok: false, error}`，**不记 webhook 地址**
- **飞书签名校验**：配了 `ALERT_FEISHU_SECRET` 就带 `timestamp` 与 `sign`（以「时间戳 + 换行 + 密钥」为 key，对空串做 HmacSHA256，再 Base64）
- **邮件渠道**：标准库 `smtplib`，不加依赖；`SMTP_TLS=ssl`（465 端口）或 `starttls`（587 端口），超时 10 秒。收件人 = `ALERT_EMAIL_TO` + 规则接收人里的邮箱地址（接收人里的名字仍只用于 @ 提示）。规则选了邮件而服务器没配 SMTP，记失败「未配置邮件」
- **测试告警**：`POST /api/system/alert-rules/test`（可指定渠道），走真实推送链路，返回各渠道结果与错误码；不写告警记录，写审计日志。告警规则页显示每个渠道是否已配置，可逐个「发测试消息」。服务器上用 `python -m app.cli alert-test`，任一渠道失败退出码非 0
- **推送失败重推**：`retry-alerts` 每 10 分钟；只管 high / critical、全部渠道都没成功、推过不到 3 次、24 小时以内、写入超过 5 分钟（避开正在推送的）的告警。先用条件 UPDATE 把推送次数加一（认领），再推，重叠执行不会重复推；只要一个渠道成功就算送达
- **端到端测试**：本地起 HTTP 桩（标准库 `http.server`，真实 HTTP 往返，不 mock httpx），余额耗尽、供应商侧任务失败、pending 超时各触发一次，断言桩收到消息、记录为已送达；桩返回错误码时记录为失败、`retry-alerts` 重推后送达。反向验证：把判定改回只看 HTTP 状态码，测试必须失败
- **H-03 服务期提醒**：`evaluate-alerts` 只提醒试用 / 正式中的客户（已暂停、终止、归档的不提醒）：30 / 15 / 7 天与到期当天各一次，**过期后每天一次**（「已过期 N 天，仍在监测」），不自动暂停（口径 5）。`GET /api/system/workspaces/expiring?days=30` 列出将到期与已过期的客户；「客户与套餐」页的服务期列按剩余天数标色，可只看 30 天内到期的

**第 3 批（客户只读视图后端）实现口径（2026-10-19）**：

- **作用域**：`/api/client/*` 只给客户账号（内部账号 403）；客户从账号的绑定推出，路径里不带客户；品牌用查询参数 `brand_id`，在本客户内校验，读不到 404。客户已终止或已归档时 403 `SERVICE_ENDED`（暂停中仍可看历史数据）
- **独立实现**：返回模型全部定义在 `app/api/client/`，统一加 `Client` 前缀（避免与管理端同名被 OpenAPI 改名）。指标口径与管理端同源（`services/metrics`：校正值优先、比率带 x/n、显著性），时间窗口、数据断层、作品引用统计从管理端的 API 层挪到 service 层，两边共用计算、各自定义返回
- **给什么、不给什么**（口径 4）：
  - 概览与看板：提及率、Top1 / 3 / 10、负面率、平均排名、情感、按平台拆分、对照组基线。**不给**按层级拆分（监测层级是内部配置，与成本挂钩）、计划检测次数、告警阈值；样本只给有效回答数与「数据不完整」标记
  - 趋势：断层只标日期与「数据口径调整」，不给数据来源、版本与登记说明
  - 问答明细：回答原文、本品提及与情感、四象限、信源三色与是否被引用、品牌排名、截图签名链接。**不给**检索词、推荐追问、推理过程、原始响应、判定来源与校正记录、分享链接、内部 id
  - 竞品：排名榜、按平台的榜单、正负面口碑词（不带「一键转内容任务」与问题 id）
  - 作品效果：只含已发布的文章（`article_url`）：标题、链接、平台、发布时间、被搜到 / 被引用 / 带出品牌的次数、引用率 x/n、收录滞后期；不区分系统内发布还是外部登记
- **零泄露三道测试**（见上）；另有客户账号拿别的客户的品牌、回答 id 一律 404 的用例

**第 4 批（客户视图前端与白标）实现口径（2026-10-19）**：

- **客户视图是独立的前端入口**：`web/client.html` → `src/client/`，路径 `/c/...`（登录 `/c/login`、接受邀请 `/c/invite`）。管理端主包里有系统名和「Prompt 与模型」「成本与服务费」这类路由名，客户打开开发者工具就能看到；独立入口的包里只有客户视图自己的代码。共用的只有接口客户端、格式化、图表与加载态组件。代价：Nginx 加一段 `location /c/`（《部署与运维方案》§10.1），开发服务器用一个小插件把 `/c/*` 指到 `client.html`
- **两边互相跳转**：客户账号在管理端登录（或打开管理端地址）会被送到 `/c/`；内部账号打开 `/c/` 被送回管理端。客户的邀请链接直接给 `/c/invite?token=…`
- **白标**（口径 6）：全局「交付品牌」（名称 + logo，存 `system_setting.delivery_brand`）+ 按客户覆盖（`delivery_setting.display_name` / `logo_oss_key`）。客户视图的页头、浏览器标题、图表 PNG 的页脚与文件名都用它；没设置时显示中性的「AI 搜索可见度」，**不出现系统名、数据供应商与模型名**。logo 只收 png / jpg / webp、≤ 1 MB，按文件头判断类型（不收 SVG：能带脚本）；接口只返回「有没有 logo」，图片经鉴权接口读字节、前端转成 data 地址显示（本地存储的签名链接是 `file://`，开发环境显示不出来，M4 配图同一个坑；CSP 允许 `data:`、不允许 `blob:`）
- **管理端新页面「交付与白标」**（仅 owner）：全局交付品牌、各客户的覆盖（第 6 批在同一页加报告周期与客户推送渠道）
- **工具痕迹的静态检查**：`check_code_rules.py` 扫 `web/src/client/`，出现「GEO」「运营后台」「模力」「Claude」等即失败；浏览器验收时同样检查页面文字

**第 5 批（复盘报告）实现口径（2026-10-20）**：

- **数据快照**（起草时一次算好，整份存 `report.data_snapshot`；预览、PPT、数字校验、客户端都只读快照，已发布的报告不随后续人工校正变动）：
  - 周期：业务日（北京时间）`period_start` – `period_end`，不能晚于今天、不超过 92 天；上期 = 紧挨着的等长一段。可只选部分平台（默认全部）
  - 指标与看板同口径（`services/metrics`）：本期与上期的提及率、Top1 / 3 / 10、负面率（x/n、变化百分点、显著与否及原因）、平均排名、情感分布、有效回答数与「数据不完整」标记；按平台拆分；对照组同期基线；竞品排名前 5（含本品）；每日提及率与 7 日滚动，断层只标「口径调整」
  - 本期动作 = 周期内发布的文章（`article_url.published_at` 落在周期内：系统内发布与外部登记都算）；效果 = 周期结束前 60 天内发布的文章（最多 10 篇）的 Before / After（E-13，已扣除对照组，带置信度与理由）；被引用的内容 = 周期内被 AI 搜到 / 引用过的已发布文章（前 10）
  - **下期计划素材**（只给模型与审阅人，不进客户端）：四象限分布与「没被搜到 / 搜到没引用 / 引用了没带出品牌」各涉及的问题；未完成的内容任务按类型计数；检索词缺口**只给数量与涉及的问题，不给检索词本身**；负面口碑词（客户视图本来就有）。未发布文章的标题不进素材——报告是要给客户看的，检索词与未发布内容不能经模型「转述」出去（口径 4；零泄露的金丝雀测试覆盖到报告正文）
- **起草**：`POST .../reports` 建一行 `generating`（同一品牌同一周期的版本号顺延），派发异步任务 `report_generate`；任务里先在一个已提交的事务里算快照，再在事务外调用模型（不持有数据库连接），最后写初稿。模型输入全部由快照拼成文字（每个比率都写 x/n，计数直接给出），同时存进快照，改稿后的数字校验对照的就是这一份。输出必须是四个二级标题且顺序不变，否则任务失败、报告记 `failed` 与原因（可重新起草）。同一品牌同一周期正在起草时 409 `JOB_RUNNING`
- **两项校验**（标给审阅人看，不自动拒绝；读取时按当前正文现算，不落库——改稿后自然是新结果）：
  - 数字：正文里的每个数字（整数、小数、百分数；去掉千分位逗号、不计正负号与列表序号）都要能在本次模型输入或报告周期的日期里找到，找不到的连同前后文列出
  - 工具痕迹：系统名（GEO、模力）、模型与厂商名（Claude、Anthropic、GPT、OpenAI 等，以及这次实际调用的模型名）、「prompt / 提示词」；**客户被监测的 AI 平台名（DeepSeek、豆包……）不算**
- **审阅与发布**（文章同一套「先认品牌再认权限」）：起草、改稿、重新起草要 `GENERATE_ARTICLE`；标记已审要 `REVIEW_ARTICLE`；发布、撤回只给 owner。状态：`generating` → `draft` →（标记已审）`reviewed` →（发布）`published`；已审的改稿退回 `draft`，已发布的不能改（409），要改先撤回。**同一周期发布新版本时，旧的已发布版本自动撤回**——客户手里同一周期只有一份。重新起草 = 同一周期的新版本，旧版本原样留着。全部动作写审计日志
- **PPTX**（`python-pptx`，16:9，原生图表可编辑）：封面（交付品牌 logo 与名称、报告标题、品牌、周期、数据截取时间）→ 核心指标 → 趋势折线图 → 按平台拆分 → 竞品排名 → 本期发布的内容与效果 → 四段正文（过长自动分页），每页页脚是交付品牌与周期。**文件属性显式覆盖**：`python-pptx` 默认写入「generated using python-pptx」和它作者的名字，作者、最后修改人改成交付品牌，备注清空（测试解包检查，含图表内嵌的数据表）。webp 的 logo 用 Pillow 转成 png 再放进去。发布时生成一次存起来（之后就是客户拿到的那份），草稿下载时现生成；下载接口经鉴权直接返回文件字节（本地存储的签名链接是 `file://`，与 logo 同一个原因），文件名只用 ASCII（`report-YYYYMMDD-vN.pptx`）
- **在线预览与 PDF**：预览组件按快照画指标卡、趋势图、平台与竞品表、发布内容与效果，正文按安全的 Markdown 子集渲染（标题、段落、列表、加粗，不渲染 HTML）；打印样式只留报告本身，「下载 PDF」= 浏览器打印另存（口径 1）。管理端：品牌下新页面「复盘报告」（列表、起草、编辑与预览、校验结果、审阅发布）；运营总览的「⑦ 复盘报告」接上
- **客户端**：`GET /api/client/reports?brand_id=`、`/reports/{report_id}?brand_id=`、`/reports/{report_id}/download?brand_id=`，**只给已发布的**；返回标题、周期、数据截取时间、终稿正文与图表数据，**不给**模型初稿、下期计划素材、模型输入、校验结果、模型与 prompt 版本、审阅人。客户视图加「复盘报告」列表与详情（预览、下载 PPTX、打印）。下载限流与审计在第 6 批（G-05）
- **零泄露**：金丝雀世界里加一份已发布报告（由 Mock 模型按输入起草：它把输入里的数字与素材原样写进正文，素材里若混进检索词或未发布标题就会被测出来）和一份带金丝雀的草稿报告、模型初稿、模型名与 prompt 版本；下载的 PPTX 解包后（含 `docProps` 与图表内嵌的数据表）同样扫金丝雀与「python-pptx」痕迹；越权测试的 B 客户夹具补 `report_id`

**第 6 批（导出限流与审计、定时起草与推送）实现口径（2026-10-20）**：

- **哪些算导出**（口径 7）：服务端产出的文件——报告 PPTX 下载（管理端与客户端）、文章 Word 导出、审计日志导出。返回文本供复制的 Markdown / 纯文本 / 公众号 HTML 不算（内容本来就在页面上）；图表 PNG 在浏览器里生成，不经服务端
- **限额与计数**：owner 不限；其余内部账号（运营、审核员）按 `operator` 额度，客户账号按 `client` 额度，默认 50 / 20 次每业务日（北京时间），存 `system_setting.export_limits`，owner 在「用户与权限」页改。**计数就是审计日志**：当天 `action = export` 的条数，不另设计数器；检查与写审计在同一个事务里、按账号加事务级咨询锁，并发的两次导出不会一起越过上限。先计数后产出文件：超限 429 `EXPORT_LIMIT`（提示今天已用几次、明天再来），不白生成；产出失败的那次照样算一次（少见，不值得为它做补偿）。owner 的导出照样写审计
- **审计日志页**（owner，《API 接口规范》§8 原计划的端点）：按操作、账号邮箱、客户、时间筛选，分页；导出 CSV（UTF-8 带 BOM，Excel 直接打开不乱码；最多 1 万行，超出提示缩小范围）。审计日志本身只能追加（A-11），这里只读
- **客户推送渠道**（按客户，owner 在「交付与白标」页设置）：企业微信群机器人、飞书群机器人（可带签名密钥）、收件邮箱（最多 10 个）。webhook 地址与密钥用 `MFA_ENCRYPTION_KEY` 加密后存（与 MFA 密钥同一套机制），接口只返回「已配置」，不回显；地址只收 `https://qyapi.weixin.qq.com/`、`https://open.feishu.cn/`、`https://open.larksuite.com/` 开头的（服务端要往这个地址发请求，任意地址等于开了一个出网口子），其余 422 `BAD_WEBHOOK`。可以「发测试消息」逐个渠道验证，判定规则与我们自己的告警一样按返回体的错误码（第 2 批）
- **推送什么**（口径 2）：发布后推一次，内容只有交付品牌、报告标题、周期、「本期结论」的前几条（去掉 Markdown 记号，不超过 400 字）和客户视图的登录链接（`PUBLIC_BASE_URL` + `/c/login?next=/reports/{id}`，要登录才能看）；**不带附件、不带免登录链接**，不出现系统名。邮件的发件人沿用服务器的 `SMTP_FROM`（上线时显示名要改成交付品牌或中性名称，《运维手册》提醒）
- **推送时机**：发布即推（异步，发布本身不等外部请求）；没配置任何渠道就不推。推送结果写回报告（`pushed_at` 只在至少一个渠道成功时记、`push_result` 每个渠道的结果与错误码），编辑页显示；失败不自动重推，owner 可以「重新推送」（同一份报告可重复推，每次都写审计 `report_push`）。撤回不推送
- **按周期定时起草**：`delivery_setting.report_cycle`（不起草 / 每周 / 每月）。计划任务 `schedule-reports` 每天跑一次：试用 / 正式中的客户，按周期取「最近一个已经结束的完整周期」（每周 = 上周一至周日，每月 = 上个月），这一期在该品牌下还没有报告（失败的不算）、期内有回答，就以 `origin = scheduled` 起草；已经有了就跳过——哪天漏跑，第二天会补上，重复跑不会多起草。只起草，不发布、不推送（口径 2）；起草了几份就给我们自己的告警渠道发一条提醒（low 级，按客户一条），审阅入口仍是「复盘报告」页
- **前端**：「交付与白标」页每个客户一行加报告周期与推送渠道（展开编辑、测试消息）；报告编辑页显示推送结果与「重新推送」；「用户与权限」页加导出限额；系统管理新页面「审计日志」

**第 7 批（收尾）口径（2026-10-20）**：

- **退出标准逐项核对**，每项写明证据（测试名、反向验证、验收脚本），见下方「M5 退出标准核对」
- **客户入口的包扫描进 CI**：第 4 批是在验收时手动查的「从 `client.html` 出发能加载到的每个文件里没有系统名与管理端接口路径」；第 5 批起报告预览复用了共用组件，客户入口能加载到的文件变多了，手动查守不住。改成 `scripts/check_client_bundle.py`：构建后从 `dist/client.html` 出发，顺着脚本、样式与动态加载的引用走遍能加载到的每个文件，出现系统名、数据供应商与模型名、`/api/admin`、`/api/system` 即失败；CI 的 `web` 任务构建后跑。反向验证：往客户端组件里写一个「GEO」，检查必须失败
- **关键防线回归**：后面几批改过的代码可能削弱前面的防线，收尾时把 M5 的几道主防线再反向验证一遍（客户账号挡在管理端外、客户端只给客户账号、零泄露金丝雀、告警按错误码判定）
- **页面验收**：M5 新增与改动的页面（用户与权限、告警规则、客户与套餐、交付与白标、审计日志、复盘报告列表与编辑、客户视图全部页面）明 / 暗 / 手机三套重跑一遍
- **服务器操作清单**：M5 上线要做的全部操作汇总进《总索引》「下一步」与 PR 描述；生产上的告警链路实测由你在服务器上按《运维手册》§3.15 清单做

### M5 清单

- [x] 迁移 015：账号分列约束（owner 全局、其余角色绑客户；一个客户账号只绑一个客户）、邀请可撤销、告警推送次数、报告数据快照与版本唯一、`delivery_setting`（白标、报告周期、客户推送渠道，显式开启并强制 RLS）；`report` 默认路由与导出限额默认值（《数据库设计》§4 ⑫）
- [x] 复盘报告 prompt v1 基线 `report`（《Prompt 设计规范》§3.8，与文档逐字一致）
- [x] H-05 账号分列：客户账号在 `/api/admin`、`/api/system` 一律 403（路由级依赖；客户账号遍历全部管理端与系统管理路由的测试，修复前确实失败）；邀请与接受时校验账号类型与客户绑定、同一邀请重发即作废旧链接、邀请可撤销；用户管理（内部 / 客户分栏、邀请链接只显示一次、停用即下线、增删内部角色、解除客户绑定、待接受的邀请与撤销）；令牌接口带 `user_type`，客户账号登录后进落脚页（第 4 批换成客户视图）。新页面「用户与权限」（仅 owner）三套截图验收；反向验证：接受时的类型校验、重发作废旧链接
- [x] 告警链路：按返回体判定推送成败、飞书签名、邮件渠道（标准库 smtplib）、规则渠道都没配置时改推已配置的渠道、测试消息（「告警规则」页的推送渠道卡片与 `alert-test`）、high / critical 推送全部失败的重推（`retry-alerts`，条件 UPDATE 认领）；本地 HTTP 桩端到端测试（余额耗尽、供应商侧任务失败、pending 超时、错误码当失败并重推、三次后放弃、兜底渠道、邮件收件人）；webhook 地址不进日志。H-03：到期列表接口、「客户与套餐」页按剩余天数标色并可只看 30 天内到期、终止 / 暂停 / 归档不提醒、过期后每天提醒。反向验证：判定改回只看状态码、去掉兜底、恢复 httpx 日志，对应测试都失败。生产上的实测（真实渠道、外部心跳）见《运维手册》§3.15 清单
- [x] G-03 / G-04 客户只读视图后端：`/api/client/*` 八个接口独立实现（`me`、概览、看板、趋势、问答明细与详情、竞品、作品效果），返回模型全部 `Client` 前缀；时间窗口、数据断层、作品引用统计挪到 service 层与管理端共用。零泄露三道测试（字段名禁用词 + 只许客户端自己的模型、金丝雀遍历全部客户端接口、内部账号与误挂客户角色的内部账号 403、别的客户的品牌与回答及对照组回答 404）；与管理端同口径的数字对照测试。反向验证：加 `cost` 字段、去掉层级过滤、把推理过程换个字段名塞进详情、去掉账号类型检查，对应测试都失败
- [x] G-03 前端与 G-07 白标：客户视图独立入口（`client.html` → `src/client/`，`/c/...`）：登录、接受邀请、概览、指标看板、趋势、问答明细与详情、竞品与口碑、内容效果；客户账号进管理端被送到 `/c/`、内部账号进 `/c/` 被送回管理端；客户的邀请链接直接给 `/c/invite`。交付品牌（全局 + 按客户覆盖，名称与 logo）与新页面「交付与白标」；页头、浏览器标题、图表 PNG 的页脚与文件名用交付品牌。客户入口能加载到的全部文件里没有系统名与管理端接口路径；`check_code_rules.py` 扫 `web/src/client/` 的工具痕迹（反向验证过）；新页面三套截图验收，客户页面文字检查无工具痕迹
- [x] G-01 / G-02 复盘报告：数据快照（与客户看板同口径的对照测试；下期计划素材不含检索词与未发布标题）、起草（Mock 先行，`report_generate` 异步任务，失败记原因可重新起草，任务中断显示为失败）、数字与工具痕迹校验（只标出不拦截，监测平台名不算）、审阅与发布（已审改稿退回草稿、发布只给 owner、同一周期发布新版本自动撤回旧版本、审计日志）、PPTX（原生图表与表格、文件属性覆盖、webp logo 转 png、长段落分页）、在线预览与打印（安全的 Markdown 子集，打印样式只留报告，强制浅色）、客户端报告列表 / 详情 / 下载（只给已发布的、存档的那一份）；管理端「复盘报告」列表与编辑页、客户视图「复盘报告」列表与详情三套截图验收，起草 → 校验 → 已审 → 发布 → 下载 → 打印全流程在浏览器里走通，客户下载的与发布存档的是同一份文件。零泄露补报告：金丝雀世界加已发布报告与草稿报告，PPTX 解包（含图表内嵌数据表）扫金丝雀与生成工具痕迹；越权测试夹具补 `report_id`。反向验证：检索词进素材、不覆盖文件属性、客户端给模型初稿、客户端列表不过滤状态，对应测试都失败
- [x] G-05 导出限流与审计：报告 PPTX（管理端与客户端）、文章 Word、审计日志 CSV 算导出；owner 不限，运营 / 审核员与客户每个业务日有上限（默认 50 / 20，「用户与权限」页可改），超限 429 并提示；计数就是审计日志，检查与记录同一事务加咨询锁（并发测试：6 轮 × 12 线程不超额）。新页面「审计日志」（筛选、分页、CSV 导出）
- [x] G-06 定时起草与推送：「交付与白标」页按客户设报告周期与推送渠道（企业微信 / 飞书带签名 / 邮箱；地址加密存、只写不读、只收官方域名、可发测试消息）；`schedule-reports` 每天起草最近一个完整周期（只起草不发布，重复跑不多起草，漏跑第二天补上，暂停的客户与没数据的品牌不起草，起草后提醒审阅）；发布后在后台推送（标题、本期结论、登录链接；不带附件、不发免登录链接），结果按错误码判定写回报告，owner 可重新推送，撤回不推送。本地 HTTP 桩端到端测试（成功、HTTP 200 + 错误码记失败、签名）。三套截图验收。反向验证：去掉咨询锁、去掉域名白名单、去掉「已经有了就跳过」，对应测试都失败
- [x] 收尾：客户入口的包扫描进 CI（`check_client_bundle.py`，反向验证：往共用组件里写「GEO」，源码检查漏过、包扫描拦住）；M5 主防线回归反向验证（去掉 `require_internal`、去掉客户账号类型检查、客户端返回模型多一个内部字段、推送只看状态码，对应测试都失败）；M5 新增与改动页面三套截图重跑（五个验收脚本全部通过）；退出标准逐项核对（见下）；服务器操作清单进《总索引》「下一步」与 PR 描述

### M5 退出标准核对（2026-10-20）

| 退出标准 | 结论 | 证据 |
|---|---|---|
| **客户视图零泄露（G-04）** | 达到 | ① 字段名：`/api/client/*` 全部成功响应的模型逐字段对照禁用词、且只许 `Client` 前缀的模型（`test_client_responses_define_no_internal_fields`）；② 金丝雀：B 客户全部数据、A 客户的草稿与排期文章、检索词、推理过程、原始响应、校正记录、对照组问题、成本与配额、供应商任务号、草稿报告与模型初稿里埋独特字符串，A 的客户账号遍历全部客户端接口（含报告详情与下载的 PPTX 解包后的每个部件、图表内嵌数据表）一条都不出现（`test_canaries_never_reach_client`、`test_downloaded_report_has_no_canaries_or_tool_traces`）；③ 访问边界：客户账号遍历全部 `/api/admin`、`/api/system` 路由一律 403（`test_client_account_is_kept_out_of_admin_and_system`），内部账号与误挂客户角色的内部账号进不了客户端，别的客户的品牌、回答、报告与未发布报告一律 404；④ 前端：客户入口是独立的包，`check_client_bundle.py` 扫构建产物、`check_code_rules.py` 扫源码，两道都进 CI。每一道都做过反向验证（第 3、5、7 批） |
| **告警链路实测有效** | 开发环境达到；生产待你在服务器上做 | 本地 HTTP 桩接真实请求、不 mock httpx：余额耗尽、供应商侧任务失败、pending 超时各触发一次并确认送达；HTTP 200 + 错误码记为失败、`retry-alerts` 重推后送达、三次后放弃、兜底渠道、邮件收件人（`test_alert_chain.py`）；客户推送同一套判定（`test_delivery_push.py`）。反向验证：判定改回只看状态码，两组测试都失败。生产上用真实渠道 `alert-test` 与停掉计划任务验证外部心跳，清单在《运维手册》§3.15 |

### M6 拆分与口径

> 2026-10-24 开工。M5 之后，B-02（模力指数接口）仍被网络策略拦截，D-10 商品统计依赖它的真实返回，F-17 发布平台适配器要先定平台与凭据，都排不了；M6 做 P3 里不依赖外部的两项——H-04 数据保留策略与归档、H-20 客户数据导出与删除（合规），外加一项安全加固。按依赖顺序分 7 批，每批单独提交、推送，CI 全绿再进下一批。退出标准：**客户数据删除后活跃库与文件存储零残留（自动扫描验证）；导出包里只有客户该拿到的数据**。不依赖大模型。

**开工前读代码发现的四处缺口**

1. **保留期截止日算不出来**：客户表只有状态，没有「哪天终止的」；`updated_at` 改任何字段都会刷新，不能拿来算（第 0 批补 `terminated_at`）
2. **「已归档」只是改个状态**：已终止 → 已归档一点就成，数据原样留在库里，与《管理端功能设计》§7.1「数据导出后从活跃库移除」不符。归档 = 数据已删除：第 3 批起这一跳只能由删除任务在零残留扫描通过后完成，状态接口不再允许直接改
3. **对象存储只能写和读**：没有列举与删除，删不了客户的文件，也扫不了残留；导出包可能上百 MB，整个读进内存再上传、下载也不行（第 1 批补列举、删除、按文件上传与流式读取）
4. **旧分区归档只写了 DETACH**：没写导出成什么格式、怎么校验；按月整张导出的文件里混着全部客户的数据，删除某个客户时这些文件里属于它的部分删不掉（第 4 批按客户分文件）

**五个口径（2026-10-24 确认）**

1. **保留期到了不自动删除**：到期后每天提醒，由 owner 手动删除。删除要输入客户名确认，并且必须已经下载过一份导出包，或者明确勾选「不导出直接删除」。删除不可逆，与 M5「服务期过期不自动暂停」同一个思路：自动做不可逆的事，代价比多留几天数据大
2. **导出范围 = 客户自己提供的资料 + 客户视图里本来就能看到的数据**：
   - 包含：品牌与竞品、知识库资料（入库时抽取的正文；上传的原文件不落存储，F-01）、品牌口径、问题清单、监测结果（回答原文、信源与是否被引用、品牌排名、情感，可选附截图）、已发布的文章链接与被引用情况、已发布的复盘报告（正文与发布时存档的 PPTX）
   - 不包含：成本、单价、配额、服务费、数据供应商与任务号、原始响应、检索词与推荐追问（M5 口径 4）、推理过程、判定来源与校正记录、对照组问题及其回答、未发布的文章与报告、模型初稿、模型与 prompt 版本、告警记录、内部人员
3. **删除范围**：删除该客户的全部业务数据与文件，保留三样——
   - **审计日志**：只能追加（A-11），本来就删不掉；客户有争议时这是证据
   - **成本日汇总**（`daily_cost_summary`：按日、按来源的调用次数与金额）：财务记录，成本中心的历史月份照常可查；成本明细（`cost_record`、`llm_call_log`）删除
   - **客户记录本身**：名称、套餐、服务期、服务费、保留天数与终止时间留作合同记录；联系人与备注清空；状态改为「已归档」，记下删除时间

   绑定该客户的客户账号匿名化并停用（邮箱改成占位地址、姓名清空、密码与 MFA 清除、会话全部吊销），审计日志里冗余的邮箱照留；内部账号在该客户下的角色删除，账号本身不动。**备份**：备份 bucket 锁定 30 天（WORM），31 天后由 bucket 规则删除（《部署与运维方案》§11.1）——已删除的数据最长还会在加密备份里留 31 天，到期自然消失。删除确认页、导出说明与《运维手册》都写明这一点
4. **提醒级别**：截止前 14 / 7 / 1 天各一次（low）；截止当天起每天一次（medium），直到删除。推我们自己的告警渠道（新告警类型 `data_retention`，天数可在「告警规则」页改）
5. **旧分区归档**：命令只做导出、校验、登记，默认处理 12 个月以前的分区；删除旧分区（DETACH + DROP）仍由人用迁移角色手动执行，命令把要执行的 SQL 打印出来（《运维手册》§5.3）

| 批次 | 内容 | 需求 |
|---|---|---|
| 0 文档先行 | 迁移 016、各文档的 M6 口径 | — |
| 1 客户数据导出 | owner 发起，后台打成 ZIP，7 天内可下载；对象存储补列举、删除与流式读写 | H-20 上 |
| 2 保留期与提醒 | 终止时间、截止日、提醒，「客户与套餐」页显示截止日 | H-04 上 |
| 3 客户数据删除 | 确认与前置条件、删除任务、零残留扫描 | H-20 下 |
| 4 旧分区归档 | `archive-partitions`：按客户分文件导出、校验、登记，打印删除 SQL | H-04 下 |
| 5 加固与清理 | 信源短链展开的内网地址校验（B-18）；§8 待办清理 | — |
| 6 收尾 | 文档回写、逐页验收、关键防线反向验证、退出标准逐项核对 | — |

**零残留怎么验**：删除任务结束前自动扫一遍，任一项不为零，任务失败、客户不改成「已归档」（可以重跑，删除是幂等的）

1. **数据库**：从系统目录枚举全部带 `workspace_id` 的表（与迁移 010 开 RLS 同一套发现方式，以后新加的租户表自动纳入，不靠手写清单），除审计日志与成本日汇总外按客户计数，必须全为 0；客户行的联系人与备注已清空；绑定过该客户的客户账号已匿名、停用、没有有效会话
2. **文件存储**：按客户前缀列举（截图、报告、文章配图、交付 logo、导出包、分区归档），必须为空
3. **测试**：在一个客户的每张租户表里都造数据——测试同样从目录枚举表，有表没造到数据测试自己就失败，新加的表不会漏测——每个前缀放文件；删除后扫描为零，另一个客户逐表计数一条不少。反向验证：删除时跳过一张表、一个前缀，扫描必须报出来

**导出不越界怎么验**：M5 的金丝雀世界里给 A 客户导出一份，解包后扫每个文件的文件名与内容：B 客户的全部金丝雀、A 客户的内部金丝雀（检索词、推荐追问、推理过程、原始响应、校正记录、对照组问题、成本与配额、供应商任务号、未发布的文章与报告、模型初稿、模型与 prompt 版本、告警）一条不出现，也不出现系统名、数据供应商与模型名；A 的知识库资料与已发布报告必须在（正向核对，防止什么都没导出也算通过）。反向验证：放开任何一项过滤，测试必须失败

**第 0 批（文档先行与迁移 016）口径（2026-10-24）**：

- `workspace` 补 `terminated_at`（进入「已终止」的时间；截止日 = 这一刻的北京日期 + `data_retain_days`）与 `data_deleted_at`（删除任务完成的时间）。改为「已终止」时由状态接口记下 `terminated_at`（本批就接上，后面几批算截止日时数据是全的）。迁移前就已是「已终止 / 已归档」的客户用 `updated_at` 回填（近似值，只影响提醒日期）
- 新表 `workspace_export`（导出记录：状态、是否含截图、文件 key、大小、SHA-256、各文件行数、7 天过期时间、下载次数），显式开启并强制 RLS（理由同《数据库设计》§4 ⑪）
- 异步任务类型加 `workspace_purge`（删除任务）。删除任务是系统级任务（`workspace_id` 为空、客户 id 放参数里）——挂在客户名下的话，它删该客户的异步任务记录时会把自己也删掉
- 告警类型加 `data_retention`，默认全局规则 `{"days": [14, 7, 1]}`、静默 1 天（告警规则页的阈值校验同步支持）；备份记录类型加 `partition_archive`（分区归档的登记复用「备份与分区」页的记录表，不另建表）

**第 1 批（客户数据导出）实现口径（2026-10-24）**：

- **谁、什么时候**：owner 在系统管理的「客户数据」页（从「客户与套餐」每行进入）发起。任何状态都能导出——合规请求随时可能来；数据已删除的客户 409 `DATA_DELETED`。同一客户同时只能有一份在打包（409 `EXPORT_RUNNING`）。可选「包含截图」，默认不含：截图按条存，一个客户几个月可能上万张，包会大很多
- **打包**：异步任务（类型 `export`）在 Worker 里写本地临时文件，写完上传对象存储（`exports/{客户}/…zip`），再删临时文件。读库按品牌分段、流式读取，不把一个客户的回答整份读进内存；读对象存储（截图、报告 PPTX）前先关掉数据库会话（外部调用不占连接，§1.3）；压缩是 CPU 活，而 Worker 是 gevent 协程池，每写一段让出一次，不卡住同一 Worker 上的轮询与入库
- **包里有什么**（口径 2）：文件名只用 ASCII（老版本 Windows 解压中文文件名会乱码）；CSV 是 UTF-8 带 BOM（Excel 直接打开不乱码），列名中文
  - `README.txt`：客户名、生成时间、每个文件是什么、哪些数据不在包里；`manifest.json`：每个文件的行数、字节数与 SHA-256
  - `brands.csv`，每个品牌一个目录 `brand-{id}/`：别名、产品、竞品（已确认的，含别名与域名）、自有内容域名、品牌口径、知识库清单与每份资料的正文（`knowledge/{id}.md`）、问题清单（不含对照组，不给层级与来源）、监测结果（`answers.csv`：日期、平台、问题、本品位置、情感、四象限、回答原文、提及上下文、截图文件名）、信源（标题、链接、域名、是否被引用、我方 / 竞品 / 第三方）、品牌排名、已发布文章（链接、被搜到 / 被引用 / 带出品牌的回答数、首次时间）、已发布报告（清单、正文 `reports/{id}.md`、发布时存档的 PPTX），可选 `screenshots/{回答编号}.{扩展名}`
  - 口径与客户视图同源：提及位置与情感取校正后的有效值（`answer_effective`），四象限同一套判定，对照组问题及其回答一律不进包
- **生命周期**：成功后 7 天内可下载；过期由每天的 `purge-exports` 删文件，记录留着、状态改「已过期」。失败的记原因，可以重新发起；Worker 崩溃由清扫任务标记，列表上同样显示失败
- **下载**：`GET .../data-exports/{id}/download` 经鉴权流式返回，不签发对象存储的直链——本地存储的签名链接是 `file://`；生产上每次下载也都要留痕。每次下载计数并写审计。发起与下载各算一次导出（owner 不限额，只留痕：`export`，kind 分别是 `workspace_data`、`workspace_data_download`）
- **对象存储补齐**：按前缀列举、删除（OSS 用批量删除接口，不支持时逐个删）、按文件上传（大文件自动分片）与流式读取，本地实现同样补齐。boto3 1.36 起默认给每个请求加 CRC32 校验，不少 S3 兼容服务不认，客户端改为只在接口要求时才加（`when_required`）。开发环境连不到 OSS，S3 兼容接口只做单元层面的验证，首次部署按《部署与运维方案》§9 实测
- **测试**：导出不越界的金丝雀测试（见上「导出不越界怎么验」）；包内容与客户视图同口径（有效值、四象限、不含对照组）；7 天过期删文件；下载计数与审计；同一客户重复发起 409；路径里的客户与导出记录对不上 404；本地存储的列举、删除、流式读写

**第 2 批（保留期与提醒）实现口径（2026-10-24）**：

- **截止日** = 终止时间的北京日期 + `data_retain_days`（0 = 终止当天就到期）。只对「已终止、数据还没删」的客户有意义；保留天数可以在终止后改（延长或缩短，截止日跟着变，改动照常写审计）。客户详情与列表补 `terminated_at`、`retain_until`、`retain_days_left`、`data_deleted_at`
- **提醒**（口径 4，`evaluate-alerts` 每天跑）：截止前 `data_retention.days`（默认 14 / 7 / 1）天各一次，low 级「{客户} 数据保留期还剩 N 天」；截止当天起每天一次，medium 级「{客户} 数据保留期今天到期 / 已过 N 天」，标题按天变，静默期挡不住下一天。正文写明截止日、先导出再删除、**不会自动删除**。暂停、试用、正式、已归档与数据已删除的客户都不提醒
- **列表**：`GET /api/system/workspaces/retention` 列出已终止、数据还没删的客户，带截止日、剩余天数（负数 = 已过）、最近一次导出（状态、时间、是否下载过），截止日早的在前。「客户与套餐」页给已终止的客户标截止日与剩余天数（按剩余天数标色，与服务期同一套），可以只看「保留期 30 天内到期或已过」的；「客户数据」页加「数据保留期」卡片（终止时间、保留天数可改、截止日）
- **测试**：截止日按北京日期算（UTC 傍晚终止算第二天）；提醒的天数、级别与不提醒的状态；截止后每天都提醒（反向验证：去掉「截止后每天」，测试失败）；列表的过滤与排序；改保留天数后截止日跟着变

**第 3 批（客户数据删除）实现口径（2026-10-24）**：

- **前置条件**（`POST .../data-deletion {confirm_name, skip_export}`，只给 owner）：客户是「已终止」（或 M6 之前手动归档、数据还在的），否则 409 `NOT_TERMINATED`；数据已删除 409 `DATA_DELETED`；`confirm_name` 与客户名逐字一致，否则 422 `CONFIRM_MISMATCH`；下载过至少一份导出包，或 `skip_export = true`，否则 409 `EXPORT_REQUIRED`（导出包本身也会被删——没下载过的包删除后就没了，所以要求「下载过」而不是「生成过」）；该客户没有正在排队或运行的异步任务（含导出），否则 409 `JOB_RUNNING`；同一客户已有删除任务在跑 409 `DELETION_RUNNING`。截止日没到也能删（客户主动要求删除时不必等）
- **删除任务**（异步，系统级：`workspace_id` 为空、客户 id 在参数里——它要删该客户的全部异步任务记录，不能把自己也删掉）：
  1. 从系统目录枚举带 `workspace_id` 的表（与迁移 010 开 RLS 同一套发现方式），去掉保留的 `audit_log`、`daily_cost_summary`，按外键依赖排好顺序（子表在前）；每张表按 `(tableoid, ctid)` 分批删除、每批一个事务——分区表的 `ctid` 只在单个分区内唯一，只按 `ctid` 删会误删别的分区里同位置的行
  2. 删之前先记下绑定该客户的客户账号；删完把它们匿名化并停用（邮箱改成 `deleted-{id}@deleted.invalid`、姓名改成「已删除的客户账号」、密码与 MFA 清除、会话与恢复码删掉）。内部账号在该客户下的角色随角色表删除，账号本身不动
  3. 对象存储按 `workspace_prefixes()` 逐个前缀列举、删除（截图、报告、文章配图、交付 logo、导出包、分区归档）
  4. 客户行清空联系人与备注
  5. **零残留扫描**：同一套目录枚举逐表按客户计数、全部为 0；客户行的联系人与备注为空；记下的客户账号都已匿名、停用、没有会话；每个前缀列举为空。任一项不为零，任务失败、列出残留，客户不改成「已归档」；删除是幂等的，修好后重跑即可
  6. 扫描通过才把客户改为「已归档」、记 `data_deleted_at`；结果（各表删除行数、文件数、匿名的账号数、扫描结果）写进任务结果与审计日志（`delete`，对象 `workspace_data`；发起与完成各一条）
- **删除之后**：该客户的管理端路由一律 404（数据没了，也不能再往里写）；导出 409 `DATA_DELETED`；客户行不能再改（`PATCH` 409）；状态接口不再允许「已终止 → 已归档」（只能由删除任务完成）；成本中心的历史月份照常可查（成本日汇总还在）；审计日志照常可查
- **预览**（`GET .../data-deletion`）：能不能删与原因（上面的各个错误码）、各张表要删的行数、最近一次下载过的导出包、保留期截止日、保留的三样、备份说明（加密备份最长再留 31 天）、最近一次删除任务的状态与结果
- **前端**：「客户数据」页底部「删除客户数据」卡片：预览、保留什么、备份说明；输入客户名、没下载过导出包时可勾选「不导出直接删除」；按钮只有客户名输对才可点，再弹一次浏览器确认。删除后页面显示删除时间与各表行数
- **测试**：在 A 客户的每张租户表里都造数据（测试按同一套目录枚举，有表没造到数据测试自己失败），每个前缀放文件，绑一个客户账号、一个同时属于 B 的内部账号；删除后 A 逐表为 0、前缀为空、客户账号匿名停用、内部账号与它在 B 的角色还在，B 逐表计数一条不少、文件都在；成本日汇总与审计日志还在；前置条件的每个错误码；删除后管理端 404、导出与修改 409。扫描本身的反向验证做成测试：让删除跳过一张表、一个前缀，任务必须失败、列出残留、客户不改成「已归档」

**第 4 批（旧分区归档）实现口径（2026-10-24）**：

- **归档哪些**：`raw_answer`、`answer_reference`、`answer_brand_ranking`、`answer_keyword_eval`、`answer_video`、`cost_record`、`llm_call_log` 七张分区表里，月份早于「本月往前推 N 个月」的分区（默认 N = 12，口径 5）。审计日志不归档：它是证据、体量小，留在库里
- **导出成什么**：每个分区按客户拆成文件——`archive/ws-{客户}/{表}/{YYYYMM}.jsonl.gz`，没有客户的行（系统级的大模型调用）放 `archive/global/{表}/{YYYYMM}.jsonl.gz`。每行一个 JSON，由数据库的 `to_jsonb(行)` 生成（类型最忠实：日期、金额、数组、JSON 字段、IP 原样），恢复时用 `jsonb_populate_record` 原样放回。按客户拆是为了删除客户数据时能把它的归档一起删掉（`workspace_prefixes()` 已包含 `archive/ws-{客户}/`）——按月整张导出的话，删除某个客户时归档里的那部分删不掉
- **怎么导**：经父表、按月份范围读（分区裁剪只读这一个分区），按客户排序流式写本地临时 gzip；数据库会话关掉后再上传（外部调用不占连接）
- **校验**：上传后从对象存储读回每个文件，SHA-256 与写出时一致、解压后的行数与写出时一致；同时按客户重新数一遍库里的行数，三者都对上才登记
- **登记**：每张表每个月一条 `backup_record`（`kind = partition_archive`）：表、月份、行数、每个文件的 key / 客户 / 行数 / 字节数 / SHA-256、已校验。已有登记且行数没变的跳过（重复跑不重复导）；行数变了（有补写进旧分区的数据）重新导出、再登记一条
- **删除旧分区仍由人执行**（口径 5）：某个月七张表都校验通过后，命令把这个月的 `DETACH PARTITION` + `DROP TABLE` 打印出来（一个事务里），由你用迁移角色执行（geo_app 没有这个权限，也不应该有）；同时给我们自己的告警渠道发一条 low 级提醒。分区页给已归档的分区标「已归档」，删掉之前可以对照
- **恢复**：《运维手册》§5.3 写明从归档文件恢复一个月的步骤（迁移角色重建分区 → `\copy` 导入 JSON 行 → `INSERT … OVERRIDING SYSTEM VALUE SELECT (jsonb_populate_record(…)).*`）；恢复用的 `INSERT` 语句就是代码里的常量，测试按它恢复一遍再比对——没验证过恢复的归档不算归档
- **命令**：`python -m app.cli archive-partitions [--keep-months 12] [--dry-run]`。每月一次的计划任务（心跳 `HEARTBEAT_URL_ARCHIVE_PARTITIONS`）；`--dry-run` 只列出要归档的分区与行数
- **测试**：用迁移角色建一个 14 个月前的分区，造 A、B 两个客户与系统级的行；归档后每个客户一个文件、内容可解析、行数对、登记已校验；重复跑跳过；补写一行后重新导出；执行打印出的删除 SQL 后按常量里的 `INSERT` 从归档文件恢复，与原数据逐行一致；删除 A 的数据时它的归档文件一起删掉

**第 5 批（加固与清理）实现口径（2026-10-24）**：

- **信源短链展开（B-18）**：入库时把信源里白名单内的短链（`t.cn`、`b23.tv` 等）展开成原文地址，原来用 `httpx.head(follow_redirects=True)`——每一跳都不做地址校验，短链服务（或被劫持的短链）跳到 `127.0.0.1`、`169.254.169.254` 这类地址时，服务器会照着去请求。改为 `safe_fetch.resolve_redirects`：与知识库抓取同一套规则（只许 http / https、默认端口、不带账号密码、域名解析出的每个地址都是公网、连接已校验的 IP 防 DNS 重绑定、不走环境变量里的代理），自己一跳一跳地跟、每跳重新校验，最多 5 跳；只发 HEAD（服务端不支持 HEAD 时退回 GET、不读正文），不回传任何内容；任何一跳不合规就放弃展开、保留原链接（只影响这条信源能不能与我方文章对上，不影响入库）。进程内缓存不变
- **待办清理**：§8 里「M2 有意简化」各项已在 M3 – M5 做完的划掉（一键建选题与生成应对内容、校正快捷键、跨客户校正队列、服务期到期告警），只留「检索词等聚合表现算」；B-18 这一条勾掉；负面率阈值是已确认的决定，改成已完成
- **测试**：展开成功、跳到内网 / 元数据地址 / 非默认端口 / 带账号密码时放弃、跳太多次放弃、HEAD 不支持时退回 GET；入库时短链跳到内网的信源保留原链接。反向验证：去掉每跳的地址校验，测试失败

**第 6 批（收尾）口径（2026-10-24）**：

- **退出标准逐项核对**，每项写明证据（测试名、反向验证、验收），见下方「M6 退出标准核对」
- **关键防线回归**：后几批改过的代码可能削弱前面的防线，收尾时把 M6 的主防线再反向验证一遍——删除后管理端 404、删除前要求下载过导出包、导出不含对照组、导出记录表的 RLS、零残留扫描查存储
- **页面验收**：M6 新增与改动的页面（客户与套餐、客户数据的保留期 / 导出 / 删除、备份与分区）明 / 暗 / 手机三套重跑；M5 第 2 批的客户与套餐 / 告警页脚本一并回归
- **服务器操作清单**：M6 上线要做的操作汇总进《总索引》「下一步」与 PR 描述

### M6 清单

- [x] 迁移 016：客户的终止时间与数据删除时间、导出记录表（显式开启并强制 RLS）、删除任务类型、`data_retention` 告警类型与默认规则、分区归档的登记类型（《数据库设计》§4 ⑬）；改为「已终止」时记下终止时间（反向验证：去掉这一行，状态机测试失败）
- [x] H-20 客户数据导出：对象存储补列举、删除、按文件上传与流式读取（OSS 客户端只在接口要求时加校验；本地实现与 OSS 的请求形状都有单元测试）；owner 在新页面「客户数据」发起导出（可选含截图）、后台按品牌分段打包（作用域会话、读对象存储前关会话、每段让出协程）、7 天内经鉴权流式下载、每天 `purge-exports` 删过期文件；发起与每次下载都记导出与审计。包内容与客户视图同口径（有效值、四象限、不含对照组），说明与 SHA-256 清单。导出不越界的金丝雀测试；反向验证：问题清单不排除对照组、报告不按已发布过滤、把推理过程放进导出，测试都失败。新页面三套截图验收
- [x] H-04 保留期与提醒：截止日（北京日期）、`evaluate-alerts` 的 `data_retention` 提醒（截止前 14 / 7 / 1 天 low、截止当天起每天 medium，不自动删除）、`GET /api/system/workspaces/retention`；「客户与套餐」页标出截止日并与服务期一起参与「只看 30 天内到期」，「客户数据」页的保留期卡片（保留天数可改）。反向验证：去掉「截止后每天」，提醒测试失败。三套截图验收
- [x] H-20 客户数据删除：前置条件（已终止、客户名逐字确认、下载过导出包或明确不导出、没有在跑的后台任务）、系统级删除任务（目录枚举租户表、按外键排序、按 `(tableoid, ctid)` 分批删、存储按前缀删、客户账号匿名停用、清空联系人）、零残留扫描（不通过任务失败、不归档，可重跑）、「已归档」只能由删除任务完成、删除后管理端 404 与修改 / 导出 409；「客户数据」页的删除卡片。测试：A 的每张租户表都造数据（新表没造数据测试自己失败）、B 一条不少、保留的两张表还在、账号处理、每个错误码、同 ctid 跨分区只删本客户的行；扫描的反向验证做成测试（删除漏一张表 / 一个前缀，任务失败、列出残留、不归档，重跑后干净）。三套截图验收与开发库实删一次
- [x] H-04 旧分区归档：`archive-partitions`（七张事实表、12 个月以前、按客户分文件的 `to_jsonb` JSON 行、读回校验字节与行数并复数库里的行数、登记 `partition_archive`、重复跑跳过、补写后重导、打印七张表一个事务的删除 SQL 并发提醒）；分区页标「已归档 N 行」；删除客户时它的归档随前缀一起删。测试：用迁移角色建 14 个月前的分区，按客户拆文件、内容与类型、登记、跳过与重导；执行打印的删除 SQL 后按 `RESTORE_INSERT` 恢复并逐行比对一致；读回不一致不登记
- [x] 加固与清理：信源短链展开改走 `safe_fetch.resolve_redirects`（每跳校验公网地址、默认端口、无账号密码，连已校验的 IP，只发 HEAD、不支持时退回 GET 不读正文，最多 5 跳，不合规保留原链接；反向验证：只校验第一跳，6 个用例都失败）；§8 待办清理（M2 简化项里做完的划掉、B-18 勾掉、负面率阈值改为已完成）
- [x] 收尾：M6 主防线回归反向验证（去掉删除后的管理端 404、去掉「要求下载过导出包」、导出不排除对照组、导出记录表不开强制 RLS、零残留扫描不查存储，对应测试都失败）；M6 页面三套截图重跑（四个验收脚本与 M5 第 2 批脚本全部通过，第 1 批脚本按改名后的入口更新）；退出标准逐项核对（见下）；服务器操作清单进《总索引》「下一步」与 PR 描述

### M6 退出标准核对（2026-10-24）

| 退出标准 | 结论 | 证据 |
|---|---|---|
| **客户数据删除后活跃库与文件存储零残留** | 达到 | ① 删除任务自带零残留扫描：从系统目录枚举全部带 `workspace_id` 的表逐表计数、按 `workspace_prefixes()` 逐个前缀列举、客户行联系人与客户账号都要清掉，任一项不为零任务失败、不归档；② 测试在 A 的每张租户表里都造数据（按同一套目录枚举，新表没造数据测试自己失败）、每个前缀放文件，删除后 A 逐表为 0、前缀为空，B 逐表一条不少、文件都在，保留的审计日志与成本日汇总还在（`test_deletion_leaves_no_residue_and_spares_others`）；③ 扫描本身的反向验证做成测试：删除漏一张表 / 一个前缀，任务失败、列出残留、不归档，重跑后干净（`test_scan_catches_what_deletion_missed`）；分区表同 ctid 不误删（`test_same_ctid_in_another_partition_is_not_touched`）；④ 旧分区归档按客户拆文件，归档也在删除的前缀里；⑤ 开发库实删两个客户，核对状态、文件与审计。收尾回归：零残留扫描不查存储、删除后管理端不 404，对应测试都失败 |
| **导出包只含客户该拿到的数据** | 达到 | ① 导出与客户只读端同一个原则：只写客户该看的字段，不导整张表再删列；② M5 的金丝雀世界里导出 A，解包（PPTX 再解一层）扫每个文件：B 的全部金丝雀与 A 的内部金丝雀一条不出现，我们自己写的文字里没有系统名、数据供应商与模型名，A 的知识库与已发布报告必须在（`test_export_has_no_canaries_or_tool_traces`）；③ 包内容与客户视图同口径（`test_export_package_matches_client_view`）；④ 反向验证：问题清单不排除对照组、报告不按已发布过滤、把推理过程放进导出，测试都失败（第 1 批），收尾时再验一次对照组 |

### M7 拆分与口径

> 2026-10-25 开工。M6 之后，需求清单里不依赖外部的都做完了：B-02 三个域名仍连不上，按约定不猜接口格式；D-10 依赖 B-02 的真实返回；F-17 要先定平台与凭据；M1 门槛要真实客户跑满两周。服务器上 M0 – M6 的操作一项都还没做，而《总索引》「下一步」里是各里程碑的增量清单叠在一起，第一次部署是从零直接装到最新版，照增量清单做容易漏、也有多余步骤。M7 不加业务功能：把第一次部署与以后每次升级做成不容易出错的流程，并量清楚 I-01 / I-04。按依赖顺序分 7 批，每批单独提交。**所有脚本由人在服务器上执行**，开发侧只负责写、测、在文档里提醒

**开工前读代码发现的六处缺口**

1. **间接依赖没锁版本**：`requirements.txt` 只锁直接依赖，starlette、httpx 等由 pip 每次装当时最新的，CI、开发环境与生产可能各不一样（M6 第 0 批 CI 就因此红过一次）；CI 的测试任务装 `requirements-dev.txt`、前端任务只装 `requirements.txt`，两边也可能不一致
2. **部署前的越权测试在服务器上跑不起来**：《运维手册》§4.1 要求部署前跑 `scripts/idor_test.py`，它调用 pytest，但服务器只装 `requirements.txt`（没有 pytest），也没写测试库与 `TEST_PG_ADMIN_URL` 从哪来
3. **前端原地构建**：`npm run build` 先清空 `web/dist` 再写，Nginx 直接托管这个目录——构建的那一两分钟里打开页面是空白或 404；构建失败则留下半个目录
4. **计划任务清单只在文档里**：18 个带心跳的计划任务的频率、flock、心跳变量分散在《部署与运维方案》§8 的表、`.env.example` 与各命令里；心跳地址没配时 `heartbeat()` 静默跳过——某个计划任务漏配了心跳，它停了也没人知道，目前没有任何检查
5. **上线前没有一键自检**：`Settings` 只在启动时校验必填项与三条生产规则；迁移是否到 head、本月与下月分区、应用角色的权限、Redis 是否设了密码、对象存储的列举与删除权限、`.env` 的文件权限、Worker 是否在线，都要人照着几份文档逐条手查
6. **I-01 只在演示数据上量过**：M2 记录的「跨客户总览约每个客户 40 ms、15 个客户约 0.6 秒」是演示数据外推的；I-04（全栈稳态内存 < 8GB）没量过

**四个口径（2026-10-25 确认）**

1. **依赖锁定以开发环境当前版本为准**：现有 347 个测试与全部浏览器验收脚本都跑在这套版本上。`constraints.txt` 由 `pip freeze` 生成；以后升级依赖时整体重新生成、整体重跑验收（流程写进《运维手册》）
2. **部署前的明文备份**：部署脚本自动 `pg_dump`（与《运维手册》§4.2 同一个用途：迁移失败能立即回滚）；部署成功后保留，下次部署开始时删掉上一份——任何时候服务器上最多一份明文备份。每日加密备份不受影响
3. **压测规模**：15 个客户 × 12 个月（《部署与运维方案》§2 的上限规模，71,100 条回答/月）
4. **聚合表只在压测超标时启用**：先看执行计划、加索引；仍超标才启用 §8 待办里的聚合表，不超标就把数字记进文档

| 批次 | 内容 | 解决 |
|---|---|---|
| 0 文档先行 | M7 计划、缺口与口径 | — |
| 1 依赖锁定 | `constraints.txt`；CI、部署与文档统一带 `-c constraints.txt`；直接依赖两处版本一致、全部依赖有 linux aarch64 预编译 wheel 的检查进 CI；升级流程 | 缺口 1 |
| 2 计划任务清单与上线前自检 | 计划任务清单收进代码一份，`crontab` 命令打印可照抄的宝塔条目，文档表格由检查脚本核对；`preflight` 逐项自检（只说配没配，不打印任何密钥） | 缺口 4、5 |
| 3 部署脚本 | `deploy/deploy.sh`：备份、拉代码、装依赖、越权测试、前端构建到临时目录、迁移、导入 prompt、替换前端、重启、自检；迁移之前任何一步失败都停下并退回原代码与原依赖，不重启 | 缺口 2、3 |
| 4 首次部署手册 | 《运维手册》新增「首次部署」：M0 – M6 全部服务器操作按从零开始的顺序排好；《总索引》「下一步」的分里程碑清单收拢 | — |
| 5 数据量压测 | 造 15 客户 × 12 个月规模的数据，量各页聚合接口的服务端耗时、模拟跨境网络的首屏、进程常驻内存；超标的处理 | 缺口 6 |
| 6 收尾 | 文档回写、关键防线反向验证、退出标准逐项核对 | — |

**退出标准**

- 依赖全部锁定：CI、部署、文档用同一份文件；全部依赖在 linux aarch64 上都有预编译 wheel
- `preflight` 在开发环境全绿；每一类坏配置都被它拦住；输出里没有任何密钥
- 部署脚本在模拟环境完整跑通一次；越权测试失败、前端包扫描失败、迁移失败都停在原地，不重启旧进程，代码与依赖退回原版本
- 首次部署手册覆盖 M0 – M6 的全部服务器操作
- 15 客户 × 12 个月规模下，各页服务端耗时与模拟跨境网络的首屏时间都有实测数字，超标的已处理

**第 1 批（依赖锁定）实现口径（2026-10-25）**：

- **`constraints.txt`**：`requirements-dev.txt` 的全部依赖（含间接依赖，不含 pip 自身）逐个 `名称==版本`，以开发环境当前版本为准（口径 1）。不手改，由 `python scripts/check_constraints.py --update` 从当前虚拟环境按依赖关系重新生成——只写 requirements 里的包与它们的依赖，开发时顺手装的别的包不会混进来
- **不靠人记得加 `-c`**：`requirements.txt` 开头写 `-c constraints.txt`（pip 按所在文件的目录解析相对路径），所以 CI、服务器、新人照旧 `pip install -r requirements.txt` / `requirements-dev.txt` 就自动带上锁定，《运维手册》§4.1 的命令不用改
- **`scripts/check_constraints.py` 检查（进 CI）**：
  - `requirements.txt` 里有 `-c constraints.txt` 这一行
  - `constraints.txt` 每行都是 `名称==版本`、没有重复；requirements 里直接依赖的版本与它一致
  - 按已装包的元数据展开依赖关系，分别在当前环境与目标环境（Linux aarch64、CPython 3.12，环境标记按它求值）下求出要装的包：要装的必须都锁了；锁了的必须有包要装（删依赖后留下的旧行要清掉）。只在某个平台才需要、本机没装的包读不到它的依赖，单独列出提醒
  - `--wheels`：查 PyPI 的版本信息（不下载包），每个锁定版本都要有能装在服务器上的预编译 wheel——纯 Python 的 `py3-none-any`，或 `cp312` / `abi3` 的 `manylinux` aarch64（glibc 版本不高于 2.28，Oracle Linux 8 与 Ubuntu 20.04 起都满足；服务器 `ldd --version` 更高可用 `--glibc` 放宽）（I-08）
- **CI**：两个任务的 pip 缓存键加上 `constraints.txt`；测试任务装完依赖后跑 `check_constraints.py --wheels`
- **升级流程**（《运维手册》§4.4）：改 `requirements.txt` 里的版本（新版本发布满两周、有 arm64 wheel），在 `constraints.txt` 里删掉要升级的包与只被它依赖的包的行，重装后 `--update` 重新生成；整体升级就清空 `constraints.txt`（保留文件头）在新建的虚拟环境里重装再生成。升级后跑全部测试与浏览器验收再提交。前端已经由 `package-lock.json` 锁定、部署用 `npm ci`，不另做
- **测试**：用临时文件验证各项检查（缺 `-c` 行、版本不一致、漏锁、多锁、重复、写法不对）都报错；wheel 判定用构造的文件名验证（aarch64 manylinux 2.17 / 2.28 收、2.34 拒、x86_64 拒、只有源码包拒、`py3-none-any` 收、`abi3` 收）

**第 2 批（计划任务清单与上线前自检）实现口径（2026-10-25）**：

- **计划任务清单只有一份**：`app/core/schedule.py`（18 项：名称、频率说明、cron 表达式、命令）。心跳变量名由名称推出（`HEARTBEAT_URL_` + 大写），与 CLI 执行时上报心跳用的名称是同一个函数算的（`enqueue` 带 tier）。测试核对：《部署与运维方案》§8 的表逐行一致（任务名、频率、命令、心跳变量）、`.env.example` 的心跳变量不多不少、每条命令都能被 CLI 解析、`backup.sh` 用的是同一个心跳变量。月度分区创建原来只写了「每月 25 日」，补上时间 04:30（与 03:00 的重要层入队、04:00 的长尾层入队错开）
- **`python -m app.cli crontab`**：按清单打印标准 crontab 行，每行前一行注释写任务名、频率与心跳变量；全部外层加 `flock -n`（锁文件 `/tmp/geo_<名称>.lock`），用绝对路径（项目目录与当前 Python 解释器），不依赖 PATH 与 `source activate`（§8 三个坑 ①②）。原来只有入队类与旧分区归档加 flock，其余也加：重叠执行的那一次直接跳过，没有坏处。宝塔里一个任务只能选一个周几或一个日期时，「周一、周四」「每月 1、15 日」按输出拆成两条，脚本内容相同
- **`python -m app.cli preflight`**：上线前与每次部署后跑，逐项打 ✓ / ! / ✗ / －（通过 / 提醒 / 失败 / 开发环境不查），有失败返回 1。生产专属的项只在 `ENV=production` 时查。分六组：
  - **配置**：`.env` 权限 600；连接串里没有 `.env.example` 的占位值（「换成…」）；`COOKIE_SECURE`；`PUBLIC_BASE_URL` 是 https；检测数据源不能是 mock（模力指数适配器未实现时只提醒：先别开入队与轮询计划任务）；配了 `PUBLIC_BASE_URL` 没配回调密钥时提醒「只靠轮询」；大模型密钥（Claude 或 OpenAI 兼容至少一个）；告警渠道至少一个能发（邮件要 SMTP 配齐）；`SMTP_FROM` 的显示名里没有系统名、数据供应商与模型名（M5：会出现在客户收件箱）；Sentry 没配时提醒；备份公钥（`age1` 开头）与备份 bucket
  - **计划任务心跳**：清单里每一项都配了心跳地址，且是 http(s)
  - **数据库**：应用角色能连、不是超级用户也没有 BYPASSRLS；迁移版本是 head；迁移角色能连，权限自检（`scripts/check_privileges.sql` 四条）全部通过；分区页同一套判断（本月 / 下月分区、子分区权限）；数据库时区 `Asia/Shanghai`；每份 prompt 基线都已导入、每个任务都有启用版本
  - **Redis 与 Worker**：能连；生产连接串带密码；淘汰策略是 `noeviction`（`CONFIG` 被禁用时读不到就跳过）；至少一个 Worker 应答 ping
  - **对象存储**：用探针文件（`preflight/` 前缀，跑完删除）依次试写、读、列举、签名链接（OSS 时真去下载一次）、删除、删后列举为空；哪一步失败就报哪一步
  - **服务器与应用**：系统时区是北京时间（计划任务按它触发）；磁盘余量 ≥ 30%（低于 10% 失败）；临时目录剩余 ≥ 5 GB（含截图的导出包）；前端已构建（`web/dist` 下两个入口）；已有 owner 账号、已设全局交付品牌（没有只提醒）
- **不打印任何密钥**：只说「已配置 / 未配置」与非敏感的名字（如 OpenAI 兼容的配置名、bucket 名）；每一行输出前再按全部密钥值（`SecretStr` 字段、连接串里的密码、心跳地址、OpenAI 兼容的 key）替换成 `***`，异常信息里带出来的也挡住
- **测试**：开发环境整体跑一遍没有失败；生产配置下每一类坏配置（权限 644、占位值、`COOKIE_SECURE=false`、http 的 `PUBLIC_BASE_URL`、mock 数据源、没有大模型密钥、没有告警渠道、邮件 SMTP 不全、发件人带系统名、备份公钥不对、漏配心跳）各自被拦住；迁移版本不是 head、应用角色有 BYPASSRLS、Redis 连不上、存储某一步失败、Worker 不应答都报失败；全部密钥换成金丝雀值、并让连接失败的异常带出密码，输出里一个都不出现。反向验证：去掉输出前的密钥替换，金丝雀测试失败

**第 3 批（部署脚本）实现口径（2026-10-25）**：

- **读代码又发现两处**：① 测试会读项目根目录的 `.env`（`Settings` 与心跳地址都从它取没被环境变量覆盖的项）——在服务器上跑越权测试时那是生产配置：生产的告警 webhook、心跳地址、Redis 都会被测试读到；② 测试以 `geo_app` 身份、用固定的测试密码连库，而角色是集群级对象：在生产的 PostgreSQL 里建测试库，`geo_app` 已经存在、密码是生产的，测试连不上（迁移 001 对已存在的角色不改密码，这一点是对的）
- **测试不读 `.env`**：`.env` 的位置收进 `config.dotenv_path()`（`Settings` 与心跳地址共用），环境变量 `GEO_DOTENV=none` 时不读；测试夹具设它，并把 `REDIS_URL` 指到测试用的库（`TEST_REDIS_URL`，默认本机 15 号库），测试再也碰不到 0 号库的队列
- **越权测试放进临时容器**：部署脚本用生产 PostgreSQL 容器的同一个镜像起一个临时容器（随机密码、只绑本机端口、跑完删除），`TEST_PG_ADMIN_URL` 指向它——不碰生产库与生产角色，pgvector 版本与生产一致；临时容器约占 200 MB 内存、一两分钟
- **`deploy/deploy.sh` 的顺序**（在服务器上、项目目录里 `bash deploy/deploy.sh`；`--dry-run` 只拉取并列出将部署的提交与待执行的迁移，不改任何东西）：
  1. 检查：同一时间只能有一个部署（`/tmp/geo_deploy.lock`）；工作区干净（不算未跟踪文件）；没有排队或运行中的后台任务（直接查 `async_job`，不依赖应用代码的版本；`--allow-running` 跳过，Worker 重启后任务会重跑）；拿到全部计划任务的锁（锁文件名由计划任务清单给出，正在跑的等它跑完，最多 10 分钟）——部署期间计划任务的那一次直接跳过，不会出现「新代码、旧表结构」的计划任务；心跳宽限都比部署时长长
  2. 备份：删掉上一次部署留下的明文备份，`pg_dump` 一份新的（`/www/backup/pre_deploy_<时间>_<提交>.dump`，权限 600，口径 2）
  3. 拉代码（`git pull --ff-only`，记下原提交）；装依赖（`requirements-dev.txt`：越权测试要 pytest，多出来的只有 pytest、ruff 两个开发工具，不进运行时）
  4. 越权测试（临时容器）
  5. 前端构建到 `web/dist.new`（`npm ci` + 类型检查 + 构建），客户入口包扫描
  6. 迁移（alembic 整批在一个事务里，失败时库不变）
  7. 导入 prompt 基线；用新前端替换 `web/dist`（旧版本的静态文件拷进新目录：部署时开着页面的人，懒加载的旧文件仍能取到；超过 14 天的旧文件下次部署时清掉）；重启 API 与 Worker；健康检查（`/api/health`，最多 60 秒）；等 Worker 应答；`preflight`
- **失败怎么办**：迁移之前（含迁移本身）任何一步失败——代码 `git reset --hard` 回原提交、按原来的锁定重装依赖、删掉 `web/dist.new`，**不重启**，旧版本照常服务，退出码非零；迁移之后的失败（导入 prompt、重启、健康检查、自检）不自动回退（库已经是新结构，旧代码不一定能跑），停下并打印回退步骤（备份文件路径、`alembic downgrade` 与 `git reset` 的命令）。全程输出同时追加到 `logs/deploy.log`
- **可替换的外部命令**：重启命令（默认 `supervisorctl restart geo-api geo-worker`）、健康检查地址、PostgreSQL 容器名、备份目录、Python 解释器都可用环境变量改，模拟环境与以后换进程管理方式都不用改脚本
- **测试**：① 自动测试（进 CI，几秒钟）：临时 git 仓库当远端与服务器目录，`docker`、`npm`、`curl`、Python 解释器换成记录调用的替身，验证成功路径（提交前进、前端替换、只留一份备份、重启一次）与越权测试失败、包扫描失败、迁移失败（都退回原提交、重装原依赖、不重启、前端不变）、有后台任务、工作区不干净、计划任务锁等不到、`--dry-run` 不改东西；② 模拟环境实跑一次：本机起 Docker，用生产同款镜像的容器当生产库，本地裸仓库当远端，真实的虚拟环境、迁移、越权测试（临时容器）、前端构建、API 与 Worker 进程，部署一个带新迁移的提交，再分别制造越权测试失败、包扫描失败、迁移失败各一次

**第 4 批（首次部署手册）实现口径（2026-10-25）**：

- **放在哪**：《运维手册》新增 §7「首次部署（从零到上线）」，原来的 §7 待补充顺延为 §8。按从零开始的顺序排：准备清单（账号、bucket、密钥、外部服务）→ 服务器基础 → 拉代码 → PostgreSQL → Redis → 虚拟环境与 `.env` → 建库与第一个 owner → 前端与 Nginx → API 与 Worker → 计划任务与心跳 → 备份与恢复演练 → 外部服务实测 → 最后完整跑一遍部署脚本。每一步写「验证」，做完再往下；迁移、装依赖都只做一次
- **《总索引》「下一步」收拢**：M3 – M6 各自的上线清单是给「已经上线、逐版升级」的服务器用的，服务器还一项都没做，统一改为「按《运维手册》§7 首次部署」；「进行中（需要在服务器上操作）」的四条也收进去。以后每个版本只在发布说明里写「本次额外操作」
- **B-02 接入前哪些计划任务会失败——实测，不猜**：在一个空库上、`GEO_PROVIDER=molizhishu`（适配器未实现）把 18 个计划任务逐个跑一遍，失败的是 7 个：四个入队、余额检查、每日对账、归因预生成兜底；其余 11 个正常。计划任务清单给这 7 个标上「依赖检测数据源」：`crontab` 在适配器未实现时把它们整行注释掉（接入后重新生成再加），`preflight` 的心跳检查只要求另外 11 个、「检测数据源」的提醒里点名这 7 个
- **进程**：API 与 Worker 都放 Supervisor（部署脚本用 `supervisorctl restart geo-api geo-worker`），手册给出两个程序的完整配置（uvicorn 只听本机、关访问日志、还原真实 IP；Worker 停止时等 60 秒）。用宝塔 Python 项目管理器起 API 的，改部署脚本的 `RESTART_CMD`
- **密钥**：手册里生成密钥的命令都在服务器终端里执行，结果直接写进 `.env`（PostgreSQL 密码直接生成到文件里，不在屏幕上出现）；备份私钥只在你自己的电脑上生成与保存；Redis 密码不写在命令行参数里（进 shell 历史）
- **最后一步用部署脚本**：首次部署做完后跑一次 `bash deploy/deploy.sh`（没有新提交也照常走一遍），等于把越权测试、构建、迁移、重启、自检整条链在真机上验一遍

**第 5 批（数据量压测）实现口径（2026-10-25）**：

- **规模**（口径 3）：15 个客户 × 12 个月，按《部署与运维方案》§2 的 71,100 条回答 / 月。每个客户一个品牌、6 个平台；问题：核心层 21 个（每天）、重要层 6 个（周一、周四）、长尾层 4 个（每月 1、15 日）、对照组 3 个（每天），约 4,700 条 / 客户 / 月
- **正文按真实长度造——修正第 0 批「正文压短」的说法**：当时以为正文长短只影响磁盘、不影响聚合查询，读代码与 PostgreSQL 的存储方式后发现不对：超过约 2 KB 的值才移到 TOAST，回答原文压缩后常常留在主表行里，主表变宽，全表扫描要读的页数成倍增加——压短会让结果偏乐观。磁盘够（预计 8 – 10 GB），所以回答原文按约 3 KB、原始响应按约 5 KB 造
- **怎么造**：独立的 `geo_bench` 库，不碰开发库。客户、品牌、别名、竞品、自有域名、问题、监测配置、owner 与一个客户账号用 ORM 建；**回答的形状用真实管道产生**——每个客户跑两天 Mock 检测（入队 → 提交 → 轮询 → 入库，与生产同一条路径），得到每个「问题 × 平台」的模板回答及其信源、排名、关键词、视频、成本记录；再用 SQL 按各层的频率把模板复制到 12 个月（预先分配新 id，子表按映射复制），提及位置与情感按日期重新随机，趋势有起伏。之后走真实代码做三件生产上也会发生的事：登记自有文章并重分类全部信源（`sources.reclassify`）、按全部历史重算推荐追问候选池（`backfill-candidates`）、补算昨天的归因（Mock 大模型）；记下各自耗时。最后 `VACUUM ANALYZE`（生产上由 autovacuum 做）
- **量什么**：
  - **接口**：真实的 uvicorn 进程连 `geo_bench`，用 owner 与客户账号真实登录，逐个请求各页的聚合接口（跨客户总览、客户总览、看板、趋势、问答明细、竞品、视频、四象限、信源平台权重、滞后期、检索词图谱与缺口、运营中心、候选池、成本中心、客户视图的总览 / 看板 / 趋势 / 问答），默认时间窗与接口允许的最大时间窗各量一次：冷启动一次 + 热的 5 次，记 p50 / p95；超过 500 ms 的打开慢查询日志看执行计划
  - **首屏**：构建后的前端 + 同一个 API，Playwright 模拟跨境网络（往返 250 ms、下行 2 Mbps），从打开页面到主要内容出现计时（含刷新令牌、拉页面数据），管理端主要页面与客户视图各量一次
  - **内存**：量完接口后看 API 与 Worker 进程的常驻内存（Worker 先处理一批 Mock 检测任务），加上 PostgreSQL（`shared_buffers` 3 GB 等，按 compose 的配置）与 Redis（`maxmemory 1gb`）的上限，对照 I-04 的 8 GB
- **超标怎么办**（口径 4）：I-01 的预算按「首屏 < 3 秒」倒推——跨境往返约 250 ms，刷新令牌、拉身份、拉页面数据至少三次往返，再加静态文件，留给单个聚合接口的服务端时间约 1 秒。超过的先看执行计划、加索引或改写查询；仍超才启用聚合表。没超标就把数字记进文档
- **口径之外的说明**：开发容器是 x86_64（4 核），服务器是 Ampere A1（2 核、共享），数字只作量级参考；PostgreSQL 用开发集群的默认参数（`shared_buffers` 128 MB，比生产的 3 GB 小得多，结果偏保守）
- **代码**：`scripts/bench_volume.py`（`generate` 与 `measure` 两个子命令，只在非生产环境、只动 `geo_bench`），与已有的 `bench_gevent_db.py` 并列；首屏脚本是一次性的验收脚本，不进仓库

**第 5 批实测结果（2026-10-26）**：

- **数据**：91.35 万条回答（约 7.2 万条 / 月，与规划一致）、548 万条信源、328 万条排名，整库 10 GB（回答 7.8 GB，含原文与原始响应）。造数 13 分钟（真实管道跑模板 114 秒、每个月复制约 30 秒）；真实代码在这个量上：重分类全部信源 78 秒、重算候选池 9 秒、补算一天的归因 31 秒、迁移 017 建索引 1.3 秒
- **接口**（热请求 p95，各 8 次，两个 uvicorn worker）：

  | 接口 | 改之前 | 改之后 |
  |---|---|---|
  | 跨客户总览（默认 7 天 / 30 天） | 3.5 秒 / 4.8 秒 | 0.46 秒 / 0.79 秒 |
  | 问答明细 92 天（管理端 / 客户视图） | 6.3 秒 / 5.7 秒 | 0.31 秒 / 0.36 秒 |
  | 四象限 90 天 | 1.3 秒 | 0.51 秒 |
  | 竞品与口碑 90 天 | 1.0 秒（同一接口第 6 次起 16 秒） | 0.80 秒 |
  | 其余 38 个请求 | 都在 1 秒以内 | 都在 0.7 秒以内 |

  冷请求（那段数据刚被导出、检测任务挤出缓存时）最慢 2.1 秒（跨客户总览 30 天）
- **首屏**（模拟跨境：往返 250 ms、下行 2 Mbps；冷 = 禁用缓存，第一次打开）：管理端 9 个主要页面冷 1.7 – 2.2 秒，客户视图 5 页冷 1.8 – 2.3 秒；再次打开 1.0 – 1.3 秒。加上跨境 HTTPS 握手（约两个往返 0.5 秒）最慢约 2.8 秒，在 3 秒以内（I-01）。预取页面代码之前管理端冷 2.0 – 2.4 秒
- **内存**（I-04）：API（两个 worker）合计 362 MB；Worker（gevent `-c 100`）空闲 108 MB，处理 15 个客户的检测任务后 169 MB，导出一个客户一整年的数据（87 秒、包 141 MB）峰值 150 MB。加上 PostgreSQL（`shared_buffers` 3 GB 等，约 4 GB）、Redis（上限 1 GB）、Nginx 与系统，全栈约 6 GB，低于 8 GB
- **做了的修复**（原因见「M7 实际踩到」）：迁移 017（按品牌查回答的索引、应用角色总是按实际参数规划，《数据库设计》§4 ⑭）；信源计数改为逐行关联的子查询；跨客户总览每个品牌一次查询、各客户并行；入口启动时预取页面代码。**聚合表不需要**（口径 4）：不超标

**第 6 批（收尾）实现口径（2026-10-26）**：

- **关键防线回归反向验证**：去掉 `preflight` 输出前的密钥替换、去掉部署脚本迁移前失败的退回、去掉依赖检查的 `-c` 行检查、把「测试不读 `.env`」的开关改坏，对应测试都要失败。第 5 批的两道（总览合并查询的两期边界、迁移 017 的 `plan_cache_mode`）已在第 5 批验过
- **退出标准逐项核对**，写明证据（见下）
- **压测库用完删掉**：`geo_bench` 占 10 GB，随时可用 `scripts/bench_volume.py generate` 重造
- **服务器操作**：M7 没有「首次部署」之外的额外操作——迁移 017 包含在《运维手册》§7.6 的 `alembic upgrade head` 里；以后每个版本用 `bash deploy/deploy.sh`
- **PR 描述**：补 M7

### M7 清单

- [x] 依赖锁定：`constraints.txt`（85 个包，以开发环境当前版本为准）由 `check_constraints.py --update` 按依赖关系生成；`requirements.txt` 开头的 `-c constraints.txt` 让 CI、服务器、新人照旧 `pip install -r` 就带上锁定（实测从别的目录装、把 starlette 在锁定里改成别的版本，pip 装的就是锁定的版本）；检查进 CI（直接依赖两处一致、按当前与服务器环境展开依赖后不漏锁不多锁、PyPI 上每个锁定版本都有 aarch64 manylinux ≤ 2.28 或纯 Python 的 wheel——85 个全部通过）；升级流程进《运维手册》§4.4。反向验证：只按当前环境展开、不查 `-c` 行，对应测试失败
- [x] 计划任务清单与上线前自检：`app/core/schedule.py`（18 项，含心跳宽限）是唯一来源，测试核对《部署与运维方案》§8 与 §13.1 的表（§13.1 原来只列了 9 个任务，补全 18 个；月度分区创建补上时间 04:30）、`.env.example`、CLI 解析与心跳名称、`backup.sh`；`crontab` 打印全部外层 `flock -n`、绝对路径的条目；`preflight` 六组（开发环境 28 项：20 项通过、8 项生产专属跳过，没有提醒与失败；按生产配置模拟时逐项报出 Cookie、https、大模型、备份、18 个心跳、Redis 密码、OSS 写入、系统时区），测试覆盖每一类坏配置与数据库 / Redis / Worker / 存储各步骤的失败，金丝雀测试确认输出里没有任何密钥。反向验证：去掉输出前的密钥替换、心跳不查漏配，对应测试失败
- [x] 部署脚本：`deploy/deploy.sh`；测试不读 `.env`（`GEO_DOTENV=none`，`REDIS_URL` 指测试库）；越权测试放进与生产同镜像的临时容器。流程测试 11 个（替身命令，进 CI）。模拟环境实跑（本机 Docker 里的生产库、本地裸仓库当远端、真实虚拟环境 / 迁移 / 越权测试 / 前端构建 / API 与 Worker 进程）：部署带新迁移 017 的提交成功（70 秒：越权测试 31 秒、前端 15 秒，迁移到 017、API 换新进程、`preflight` 无失败、临时容器删除、计划任务锁全部放掉）；越权测试失败、客户入口包扫描失败（客户视图里写了「GEO」）、迁移在生产数据上失败（新约束被已有的一行违反）各一次——都停在原地：代码回到原提交、依赖回到原锁定（那次提交顺带把 six 降到 1.16.0，退回后仍是 1.17.0）、迁移整批回滚（前一句注释也没留下）、`web/dist` 没动、API 进程号不变、没有重启；只在空库上能过的坏迁移在越权测试那一步（临时库迁移）就被拦住
- [x] 首次部署手册：《运维手册》新增 §7（准备清单 → 服务器基础 → 拉代码 → PostgreSQL → Redis → 虚拟环境与 `.env` → 建库与第一个 owner → 前端与 Nginx → API 与 Worker 的 Supervisor 配置 → 计划任务与心跳 → 备份与恢复演练 → 外部服务实测 → 完整跑一遍部署脚本，每步带验证），原 §7 顺延为 §8；逐条对照原来 M0、M3 – M6 的服务器操作清单，全部收进 §7（首次部署不适用的三条写进 §7.13）；《总索引》「下一步」与「进行中（需要在服务器上操作）」收拢为一条指向 §7。B-02 接入前会失败的计划任务实测得出 7 个，清单标「依赖检测数据源」，`crontab` 注释掉、`preflight` 不要求心跳
- [x] 数据量压测：15 客户 × 12 个月（91 万条回答、548 万条信源，10 GB）；接口 46 个请求热 p95 全部 < 1 秒（改之前 8 个超标，最慢 6.3 秒），首屏冷 ≤ 2.3 秒（模拟跨境，另加握手约 0.5 秒），全栈内存约 6 GB；迁移 017、信源计数逐行关联、跨客户总览合并查询与并行、首屏预取。回归：总览合并查询与分别查询逐项相同（参数化 2 组），迁移 017 的索引与 `plan_cache_mode` 有测试；反向验证：两期边界写错一位、迁移去掉 `ALTER ROLE`，对应测试失败。改动后的页面在压测库上逐页打开无控制台错误、无失败请求，未登录深链接正确跳到登录页
- [x] 收尾：M7 主防线回归反向验证（去掉 `preflight` 输出前的密钥替换、去掉部署脚本迁移前失败的退回、去掉 `-c` 行检查，对应测试都失败；把「测试不读 `.env`」的开关改坏时测试**没有**失败——`Path("none")` 恰好也不存在，结果一样。补两条断言：测试环境里 `dotenv_path()` 为空、`Settings` 不配 env_file；当前目录下真有叫 `none` 的文件也不读。补后同样的改坏两条测试都失败）；退出标准逐项核对（见下）；压测库用完删除

### M7 退出标准核对（2026-10-26）

| 退出标准 | 结论 | 证据 |
|---|---|---|
| **依赖全部锁定**：CI、部署、文档用同一份；全部依赖在 linux aarch64 上都有预编译 wheel | 达到 | `constraints.txt` 85 个包，`requirements.txt` 开头的 `-c` 让任何 `pip install -r` 都带上它（部署脚本、CI、首次部署手册都只写 `pip install -r`）；`check_constraints.py --wheels` 进 CI，每次都通过；用 Python 3.12 新建虚拟环境按锁定实装，装到的与锁定逐个一致 |
| **`preflight` 在开发环境全绿、每一类坏配置都被拦住、输出里没有任何密钥** | 达到 | 开发环境 28 项：20 项通过、8 项生产专属跳过，没有提醒与失败；按生产配置模拟时逐项报出缺的配置；测试覆盖 9 类坏配置与数据库 / Redis / Worker / 存储各步骤的失败；金丝雀测试让异常带出全部密钥，输出里一个都没有 |
| **部署脚本在模拟环境完整跑通；越权测试失败、包扫描失败、迁移失败都停在原地、退回原版本** | 达到 | 模拟环境（本机 Docker 里的生产库、本地裸仓库、真实虚拟环境 / 迁移 / 越权测试 / 构建 / 进程）部署带新迁移的提交 70 秒成功；三种失败各制造一次，代码与依赖退回、迁移整批回滚、前端与进程号不变、没有重启；流程测试 11 个进 CI |
| **首次部署手册覆盖 M0 – M6 的全部服务器操作** | 达到 | 《运维手册》§7 逐条对照原来 M0、M3 – M6 的清单，全部收进；首次部署不适用的三条写在 §7.13；B-02 接入前会失败的 7 个计划任务实测得出并标出（`crontab` 注释掉、`preflight` 不要求它们的心跳） |
| **15 客户 × 12 个月下各页耗时与首屏有实测数字，超标的已处理** | 达到 | 46 个请求热 p95 全部 < 1 秒（改之前 8 个超标，最慢 6.3 秒）；首屏冷 ≤ 2.3 秒（模拟跨境往返 250 ms、2 Mbps），加握手约 2.8 秒；全栈内存约 6 GB；见第 5 批实测结果 |

**留给服务器的**：按《运维手册》§7 做首次部署（M0 – M7 的服务器操作都在里面，迁移到 017）；以后每个版本用部署脚本。B-02 仍阻塞。

### M7 补充：首次部署按宝塔面板细化（2026-10-26）

> 服务器用宝塔面板管理。要求《运维手册》§7 每一步写清在哪做、怎么做：面板能做的在面板做，必须用命令的给命令。逐步对照宝塔的实际行为与部署脚本、自检的假设核对时，又发现几处照原文做会出错的地方，一并修掉。服务器上的操作仍由人执行。

**发现的问题**

1. **宝塔计划任务不收 cron 表达式**：只有「N 分钟 / N 小时 / 每天 / 每星期 / 每月」几种周期，`crontab` 打印的是 cron 表达式，每条都要人换算；「周一、周四」「每月 1、15 日」还要拆成两条
2. **网站目录直接选 `web/dist` 会让部署失败**：宝塔建站默认开「防跨站攻击」，在网站目录里写 `.user.ini` 并加不可删除属性（`chattr +i`）；部署脚本替换前端时删不掉旧目录，失败在迁移之后（不自动回退）
3. **宝塔站点配置自带按扩展名匹配的正则 location**（图片、`.js`、`.css`）：Nginx 里正则优先于普通前缀，`/assets/` 的一年长缓存被它的 12 小时覆盖；以后 `/api/` 下若有以这些扩展名结尾的地址，会被当成静态文件去找
4. **两套 Supervisor**：宝塔「进程守护管理器」的表单填不了 `environment`、`stopwaitsecs`，它的 `supervisorctl` 与配置位置也不是部署脚本默认调用的那套；《部署与运维方案》§3 写 API 用「宝塔 Python 项目管理器」，与《运维手册》§7.8 不一致
5. **`preflight` 一直检查不到淘汰策略**：按《部署与运维方案》§7 禁用 `CONFIG` 命令后，自检读不到 `maxmemory-policy`，只能「跳过」——最要紧的 `noeviction` 恰恰没人查
6. **`backup.sh` 把 `.env` 的行尾注释读成值**：`.env.example` 里 `BACKUP_AGE_RECIPIENT=`、`BACKUP_OSS_BUCKET=` 后面带注释，在宝塔编辑器里把值填在 `=` 后面、注释照留，备份就会失败（应用自己用 python-dotenv，不受影响）
7. **逻辑恢复会丢应用角色的设置**：角色是集群级对象，`pg_dump` 不带；《运维手册》§5.2（§3.11 的灾难恢复也照它做）重建 `geo_app` 时只补了迁移 001 的空闲事务超时，漏了迁移 017 的 `plan_cache_mode`——恢复后通用计划的问题回来，接口第 6 次起慢一个数量级，自检也查不出来
8. **密钥要手工生成、显示、复制、拼连接串**：`DATABASE_URL`、`MIGRATION_DATABASE_URL`、`REDIS_URL` 里的密码要从三个地方抄过来，拼错一个字符就连不上，密钥也在屏幕上过了一遍；另外服务器克隆的是默认分支，PR 没合进 main 时拉下来的不是要部署的代码

**口径**

1. **每一步标出在哪做**：【面板】宝塔面板；【命令】宝塔「终端」或 SSH 登录后 `sudo -i` 以 root 执行；【控制台】云厂商、GitHub 与第三方服务的网页。面板的做法与部署脚本、自检的假设冲突时用命令，并写明原因（Supervisor、Python 虚拟环境、PostgreSQL 容器）
2. **`crontab --baota`**：按宝塔「添加任务」表单的字段（任务类型、任务名称、执行周期、脚本内容）逐条打印，要拆的各成一条；换算规则在 `app/core/schedule.py`，测试保证清单里每一条都能换成宝塔的周期——以后加了换算不了的 cron，测试失败
3. **站点**：先用宝塔默认目录建站、申请证书，再关「防跨站攻击」、把网站目录改成 `web/dist`（证书续签按网站目录放验证文件，两处一致）；删掉宝塔默认的两段正则 location，我们的 location 一律 `^~`（正则不再插队）；要粘贴的内容放 `deploy/nginx-site.conf`，在面板文件管理器里打开复制
4. **Supervisor 用系统自带的**（`apt install supervisor`）：配置放 `deploy/supervisor/geo.conf`，复制到 `/etc/supervisor/conf.d/`；不装宝塔「进程守护管理器」，API 也不用 Python 项目管理器。Python 用系统自带的 3.12（Ubuntu 24.04），不用宝塔的 Python 环境
5. **`preflight` 的淘汰策略改读 `INFO memory`**：`CONFIG` 被禁用也读得到
6. **`backup.sh` 读 `.env` 与 python-dotenv 一致**：去掉值后面「空白 + `#`」开始的注释、首尾空白与成对引号
7. **`scripts/init_env.py`**：只用标准库（服务器上还没装依赖也能跑）；`.env` 不存在时从 `.env.example` 建（权限 600）；生成 `JWT_SECRET`、`MFA_ENCRYPTION_KEY`、`CALLBACK_SECRET`、`GEO_APP_PASSWORD`，拼好 `DATABASE_URL`；从 `/www/geo-data/.env` 读 `PG_PASSWORD` 拼 `MIGRATION_DATABASE_URL`，从宝塔 Redis 的配置文件读 `requirepass` 拼 `REDIS_URL`。**只填空着的或还是占位值的项，已有的值一个都不改**——`MFA_ENCRYPTION_KEY` 换了，所有人的 MFA 都解不开；`GEO_APP_PASSWORD` 建库后换了，应用连不上。**不打印任何值**，只打印填了哪几项、还有哪几项要手填；写完权限仍是 600
8. **`preflight` 新增「应用角色设置」**：应用角色的 `rolconfig` 里两项（迁移 001 的 `idle_in_transaction_session_timeout=60s`、迁移 017 的 `plan_cache_mode=force_custom_plan`）缺一项就失败；《运维手册》§5.2 的恢复步骤补上 017 那一条
9. **《运维手册》§7 重写**：原 §7.9 计划任务与 §7.10 备份对调——备份先跑通再加计划任务，否则当天凌晨 05:00 的备份就会失败告警；开头加「开始前」一步把 PR 合进 main；OSS 两个子账号给出可直接粘贴的权限策略。《部署与运维方案》§3、§4.1、§10、§10.1 同步

**完成情况（2026-10-26）**

- [x] `crontab --baota`：清单里 18 条全部换得成宝塔的执行周期（测试）；B-02 接入前 11 条、接入后 20 条（重要层、长尾层各拆成两条，名称不重复）；每条的脚本内容与 `crontab` 那一行的命令逐条一致；宝塔表示不了的 7 种写法都报错
- [x] `scripts/init_env.py`：新建时权限 600，四个密钥与三个连接串都填上，Redis 密码里的特殊字符转义，生成的 MFA 密钥 Fernet 认得，输出里一个值都没有；已有的值（含 MFA 密钥、`GEO_APP_PASSWORD`、自定义的 `DATABASE_URL`）一个都不改，权限不对的改成 600，重跑连文件都不重写；PG 密码文件、`requirepass` 读不到时留着占位值并提示先做哪一步。反向验证：去掉「只填空的」判断，测试失败
- [x] `preflight`：淘汰策略改读 `INFO memory`（测试里把 `CONFIG` 打成未知命令仍是 ✓，策略换成 `allkeys-lru` 是 ✗）；新增「应用角色设置」（迁移建的 `geo_app` ✓；没有这些设置的临时角色 ✗，点名缺的两项）。反向验证：改回 `CONFIG GET`、只查一项，对应测试失败
- [x] `backup.sh`：替身命令跑整个脚本，`.env` 里备份公钥、bucket 带行尾注释与引号，`age -r` 收到的只有公钥、两个文件都传到正确的 bucket、只有注释的心跳地址按没配处理。反向验证：换回原来的读法，测试失败（`age -r` 收到「公钥 + 注释」）
- [x] 两份照抄的配置实跑：`deploy/supervisor/geo.conf`（路径换成开发目录）交给真实的 Supervisor——两个程序 RUNNING、健康检查 ok、Worker 应答，部署脚本的默认重启命令 `supervisorctl restart geo-api geo-worker` 照常；`deploy/nginx-site.conf` 按手册的三步粘进照宝塔默认模板写的站点配置，`nginx -t` 通过，实跑 `/assets/` 一年 + immutable、`/` 与 `/c/` 有安全头、`/c/login` 返回 client.html、深链接回落 index.html、`/c` 301、`/api/health` 经反代 ok、`/api/…/x.png` 到达 API、回调路径不进日志、`/.env` 404，宝塔那两段正则忘了删也不受影响；对照组去掉 `^~`，`/assets/` 变成 12 小时、`/api/…/x.png` 被 Nginx 当静态文件 404。测试核对 Nginx 配置与《部署与运维方案》§10 逐条一致、Supervisor 的程序名与部署脚本一致；反向验证：改一条指令、去掉一个 `^~`，测试失败
- [x] 文档：《运维手册》§7 按宝塔重写（每步标【面板】【命令】【控制台】，备份与计划任务对调）、§0 加「在宝塔面板里看什么」、§5.2 与 §3.10 补 `plan_cache_mode`、§6 与 §5.4 指向 `--baota`；《部署与运维方案》§3、§4.1、§8、§10、§10.1
- **没在真的宝塔上验证的**：各版本的菜单名称、建站时写 `.user.ini` 的行为、证书续签放验证文件的位置。手册里这几处都配了确认或兜底：`ls` 查 `.user.ini` 并给出删除命令、粘贴段不碰 `root`、用 `curl` 验证缓存头与入口
- 全量 440 个测试通过

---

## 7. 开发约定

- **文档先行**：重大决策变更先改文档再改代码（《总索引》文档维护约定）
- **分支**：`main` 受保护，功能分支开发、合并前过 CI
- **提交信息**：`feat:` / `fix:` / `docs:` / `refactor:` / `test:` 前缀，正文说明「为什么」
- **迁移**：每个迁移都写 `downgrade`；涉及分区结构（`PARTITION BY`）的变更不可逆，单独评审、先在测试库演练；**全部用迁移角色执行**
- **依赖**：版本全部锁定；新增依赖先确认有 arm64 预编译 wheel（I-08）
- **代码风格**（建议）：Python 用 ruff 做格式化与检查；前端 ESLint + Prettier；前端接口类型一律由 OpenAPI 生成，不手写

---

## 8. 待办

- [ ] **接入模力指数（B-02）**：开发环境访问 `doc.molizhishu.com`、`doc.mlgeo.cn`、`business-api.molizhishu.com` 均被网络策略拦截。二选一：在云端开发环境的网络设置里把这三个域名加入允许列表；或提供接口文档与几份真实响应样本。拿到后实现 `providers/molizhishu/`（client + mapper）与 `record-fixture`
- [ ] 首次接入后录制真实响应，补全 §3.2 字段映射表中各列表的子字段
- [ ] 向供应商确认 `consumerTaskId` 去重 / 查询能力（决定 §3.5 的最终方案）
- [ ] 核对余额不足的错误码、对账汇总接口的口径（按任务日期还是扣费时间，影响跨零点任务的对账差异）
- [x] ~~检索词聚合表 `search_keyword_stat`、`diagnosis`、`source_platform_weight` 目前查询时现算，数据量上来、查询变慢再启用~~（M7 第 5 批压测：15 客户 × 12 个月下各页热请求 p95 都在 1 秒以内，继续现算；客户数明显增加时用 `scripts/bench_volume.py` 再量）
- [x] 信源短链展开的内网地址校验（B-18）：M6 第 5 批改走 `safe_fetch.resolve_redirects`，每跳校验
- [x] ~~**间接依赖没锁版本**：requirements 只锁直接依赖，starlette、httpx2 等由 pip 每次装最新的，CI 与本地、与生产会悄悄不一致~~（M7 第 1 批：`constraints.txt` + CI 检查，升级流程见《运维手册》§4.4）
- [x] 负面率标红阈值 20% 已确认（2026-10-13）；个别行业负面讨论天然偏多的客户，在 `alert_rule.negative_spike.threshold.max_rate` 里单独覆盖

---

*2026-10-10 · 依据全套设计文档重建 · 配套《技术方案》《数据库设计》《API 接口规范》《Prompt 设计规范》*
