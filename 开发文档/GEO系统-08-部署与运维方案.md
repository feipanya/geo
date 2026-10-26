# GEO 系统 · 部署与运维方案

> 服务器实测：**甲骨文云 · 新加坡 · Ampere A1（ARM64 / aarch64）· Always Free**
> **2 核 / 11.6GB 内存 / 95.8GB 磁盘（已用 10.6GB）** · Ubuntu 24.04 · 宝塔面板
> 本文讲「怎么配」；故障处置见《运维手册》。选型理由见《技术方案》。
> 更新于 2026-10-10。第一轮：新增 §3.1 数据库连接预算；`consumerTaskId` 格式加入 `brand_id`；月度建分区须用迁移角色。
> 第二轮：OSS 私有桶与最小权限（§9）；回调密钥不进日志（§10）；备份加密与防删（§11.1）；外部心跳监控（§13）。
> 更新于 2026-10-15（M4：§8 计划发布提醒落到命令；§9 embedding 与联网搜索的配置；§11 备份脚本跑完写备份记录）。
> 更新于 2026-10-19（M5：§8 新增告警重推与定时起草报告两个计划任务；§9 告警与报告推送的配置与实测）。
> 更新于 2026-10-26（M7 补充，按宝塔细化首次部署：§3 API 与 Worker 改由系统自带的 Supervisor 管；§10、§10.1 的 location 加 `^~`——宝塔站点配置自带的正则 location 会插队，实测；照抄版本放 `deploy/nginx-site.conf`）。

---

## 1. 服务器实测结论

| 资源 | 实测 | 评估 |
|---|---|---|
| CPU | 2 核 aarch64（Ampere A1，共享核心），空载 10% | **够用**。本系统 IO 密集（等 API 和 LLM 响应），非计算密集。但**不要在这台机器上跑 CPU 密集任务**（如本地向量嵌入模型），那类工作放 API 侧 |
| 内存 | 11.6GB，已用 1.1GB | **充裕**，按 §3 分配后仍有余量 |
| 磁盘 | 95.8GB，已用 10.6GB → **可用约 85GB** | **不是瓶颈**（§2） |
| 架构 | **ARM64** | 所有镜像必须有 arm64 版本（§4） |
| 实例类型 | **Always Free** | 商业风险见 §5 |

---

## 2. 磁盘测算

可用空间 ≈ 85GB − 预留 10GB ≈ **75GB 用于数据**

单条 `raw_answer` ≈ 21KB（原文 4KB + references 5KB + citations 2KB + 推理链均摊 2.3KB + 其他 1KB，× 1.5 JSONB 冗余）

| 规模 | 月增量（含索引） | 年增量 | 75GB 可支撑 |
|---|---|---|---|
| 5 客户（23,700 条/月） | 0.7 GB | 8.4 GB | **约 9 年** |
| 15 客户（71,100 条/月） | 2.1 GB | 25 GB | 约 3 年 |

**磁盘不构成约束**，甲骨文剩余配额也充足。

> **M7 实测**：15 客户一年 91 万条回答（548 万条信源），整库 10 GB，其中回答表（含原文与原始响应）7.8 GB——比上表 15 客户 25 GB / 年的估算小，按回答算每条连同信源、排名等约 11 KB。

### 分区表仍建议 P0 完成

理由**不是磁盘压力**，而是：① 事后改造需要停机迁移，越早越好；② 趋势查询（报表、月报）几乎都按时间范围，分区裁剪效果显著；③ 归档时 `DETACH PARTITION` 是秒级操作。

### 截图仍然走对象存储

不是本地装不下，而是：`pageScreenshot` **仅 180 天有效**必须转存留证；且要与 Always Free 实例解耦（**实例被回收时截图还在**）。5 客户约 7.1 GB/月，阿里云 OSS 国内区域第一年累计约 50 元。

---

## 3. 组件部署与资源分配

采集外包给 API 后不再需要 Playwright / 浏览器池，Python 依赖栈很轻（fastapi、celery、httpx、sqlalchemy、python-docx、LLM SDK，几乎无编译型依赖）。**以宝塔原生组件为主，只有 PostgreSQL 用 Docker。**

| 组件 | 部署方式 | 内存 |
|---|---|---|
| PostgreSQL | **Docker**（`pgvector`，`shared_buffers=3GB`，`--shm-size=1g`） | ~4GB |
| Redis | **宝塔**（`maxmemory 1gb`，配置见 §7） | ~1GB |
| `geo-api` | **Supervisor**（系统自带，配置 `deploy/supervisor/geo.conf`），uvicorn 2 workers | ~500MB |
| `geo-worker` | **Supervisor**（同上），celery **`-P gevent -c 100`** | ~1GB |
| 前端 Vue SPA | **Nginx 直接托管静态文件**（无 Node 进程） | — |
| Nginx + SSL | **宝塔** | — |
| 定时触发 | **宝塔计划任务**（无需 Celery Beat） | — |
| 对象存储 | 阿里云 OSS 国内区域 | — |
| CDN | Cloudflare（免费，加速前端静态资源） | — |
| 错误监控 | Sentry | — |

合计约 6.5GB，11.6GB 内存有充分余量。

API 与 Worker 不用宝塔的「Python 项目管理器」与「进程守护管理器」：前者另建虚拟环境、自己管进程，后者的表单填不了 `environment`、`stopwaitsecs`，两者的重启方式也都不是部署脚本调用的 `supervisorctl restart geo-api geo-worker`。用 `apt install supervisor`，配置照抄仓库里的文件（《运维手册》§7.8）。

> **M7 实测**（15 客户 × 12 个月的数据量，《开发执行方案》M7 第 5 批）：API 两个 worker 合计约 0.36 GB；Worker（gevent `-c 100`）稳态约 0.17 GB，导出一个客户一整年的数据时峰值 0.15 GB——都比上表的分配小得多。PostgreSQL 与 Redis 按上限算，全栈约 6 GB。

**Worker 必须用 gevent 协程池，不要用默认 prefork。** 95% 的时间在等 HTTP 响应，2 核用 prefork 只能开 2–4 进程，gevent 轻松跑 100 并发，吞吐差一个数量级。跨境调用延迟更高，协程池优势进一步放大。并发不等于可以打爆供应商——应用层要做令牌桶限流。

**两个进程被省掉**：Celery Beat（改用宝塔计划任务）、Node（前端 SPA 静态托管）。

### 3.1 数据库连接预算

`max_connections=100`。各使用方按下表分配，合计控制在 60 以内，余量留给运维、备份和突发：

| 使用方 | 进程数 | 连接池配置（SQLAlchemy） | 小计 |
|---|---|---|---|
| `geo-api`（uvicorn） | 2 workers | 每进程 `pool_size=5, max_overflow=5` | ≤ 20 |
| `geo-worker`（celery gevent `-c 100`） | 1 | `pool_size=20, max_overflow=0` | 20 |
| 计划任务 CLI（入队、对账、余额检查等） | 同时 ≤ 3 | `NullPool`，用完即关 | ≤ 5 |
| 运维 / `pg_dump` / Alembic / psql | — | — | ≤ 10 |
| **合计** | | | **≤ 55** |

**100 个协程共用 20 个连接，前提是协程在等外部响应时不占连接。** 这是 gevent 方案能成立的关键，写代码时必须遵守：

- **调用外部服务（模力指数、LLM、OSS 上传）期间，不得持有数据库连接或打开的事务。** 正确写法：短事务读 → 提交并归还连接 → 调外部 API → 新开短事务写结果
- 反例：`with session.begin(): resp = httpx.post(...)`——一次跨境调用 1–30 秒，20 个连接瞬间被占满，其余 80 个协程全部卡在等连接上，表现为"Worker 活着但吞吐掉到个位数"
- `pool_timeout=10`、`pool_pre_ping=True`：拿不到连接就报错进重试，不要无限等
- 给 `geo_app` 设兜底：`ALTER ROLE geo_app SET idle_in_transaction_session_timeout = '60s';`——忘了提交的事务 60 秒后被数据库强制断开，不会无限占连接
- **gevent 下数据库驱动必须是协作式的**，否则一次查询会阻塞整个进程的 100 个协程。**已验证**（2026-10-12）：psycopg 3.3 在 gevent monkey patch 下是协作式的——100 协程共用 20 个连接执行 `pg_sleep(0.5)`，耗时 3.07 秒（阻塞式需 50 秒），库内并发峰值 19。部署到 ARM 服务器后用 `scripts/bench_gevent_db.py` 复测一次（需求 I-03）

---

## 4. ARM64 环境要点

### 4.1 安装 Docker

⚠️ **不要用 `snap install docker`** —— snap 版沙箱限制严格，只能访问受限路径，挂载 `/www/geo-data/pgdata` 会失败。这是宝塔环境下最常见的坑。
⚠️ **不建议 `apt install docker.io`** —— Ubuntu 仓库版本旧，且不含 compose plugin。

**方式 A（优先）**：宝塔面板左侧「Docker」，按提示安装（旧版本在软件商店里，叫「Docker 管理器」）。装完 `docker compose version` 要有输出，没有就改用方式 B。

**方式 B**：Docker 官方仓库

```bash
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | \
  sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg

echo "deb [arch=arm64 signed-by=/etc/apt/keyrings/docker.gpg] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" | \
  sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

### 4.2 验证镜像支持 arm64

```bash
docker manifest inspect pgvector/pgvector:pg16 | grep -i architecture
```

> ✅ **已验证通过**（结果含 `arm64`）。输出里的 `"architecture": "unknown"` 是 buildx 的构建证明附属清单，正常现象。

**若某镜像无 arm64，用这个 Dockerfile 自建**（基于官方 postgres，确定支持 ARM）：

```dockerfile
FROM postgres:16
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential git postgresql-server-dev-16 \
 && git clone --branch v0.8.0 --depth 1 https://github.com/pgvector/pgvector.git /tmp/pgvector \
 && cd /tmp/pgvector && make && make install \
 && rm -rf /tmp/pgvector \
 && apt-get purge -y build-essential git postgresql-server-dev-16 \
 && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
```

> ⚠️ **绝不要用 QEMU 模拟运行 amd64 镜像** —— 数据库在模拟层上性能差一个数量级，稳定性无保障。

### 4.3 其他 ARM 注意事项

- **Python 包**：用 `psycopg[binary]` 而非源码编译版。带 C 扩展的（lxml、Pillow）多数有 arm64 预编译 wheel，偶尔会现场编译（慢）
- **前端构建**：ARM 上 `npm run build` 无问题
- **宝塔插件**：部分不支持 ARM，装不上时改用命令行方案

### 4.4 PostgreSQL 部署

用 compose 而非长 `docker run`——配置可进版本库，迁移时直接拷走。

```yaml
# /www/geo-data/docker-compose.yml
services:
  postgres:
    image: pgvector/pgvector:pg16
    container_name: geo-pg
    restart: always
    ports:
      - "127.0.0.1:5432:5432"
    volumes:
      - /www/geo-data/pgdata:/var/lib/postgresql/data
    environment:
      POSTGRES_PASSWORD: "${PG_PASSWORD}"
      POSTGRES_DB: geo
      TZ: Asia/Shanghai
    shm_size: 1gb
    command:
      - -c
      - shared_buffers=3GB
      - -c
      - effective_cache_size=8GB
      - -c
      - work_mem=32MB
      - -c
      - maintenance_work_mem=512MB
      - -c
      - max_connections=100
      - -c
      - random_page_cost=1.1
      - -c
      - timezone=Asia/Shanghai
      - -c
      - log_timezone=Asia/Shanghai
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres -d geo"]
      interval: 10s
      timeout: 5s
      retries: 5
```

⚠️ **`shm_size: 1gb` 必须有** —— Docker 默认共享内存 64MB，PostgreSQL 并行查询会报 `could not resize shared memory segment`。这是 Docker 跑 PG 最常见的坑。

⚠️ **镜像 tag 固定，绝不用 `latest`** —— 迁移时必须用同一个 tag。

**启动后五项验证**：

```bash
docker exec geo-pg df -h /dev/shm            # 期望 1.0G，不是 64M
docker exec geo-pg uname -m                  # 期望 aarch64
docker exec -it geo-pg psql -U postgres -d geo -c "CREATE EXTENSION IF NOT EXISTS vector;"
docker exec -it geo-pg psql -U postgres -d geo -c "SHOW shared_buffers; SHOW timezone;"
ss -tlnp | grep 5432                         # 必须只有 127.0.0.1:5432
```

最后一条尤其重要——**出现 `0.0.0.0:5432` 立刻停容器改配置**，公网暴露的 PostgreSQL 几小时内就会被扫。

**`raw_answer` 的 JSONB 字段必须建 GIN 索引**，否则按字段查询全表扫描（见《数据库设计》）。

---

## 5. Always Free 的商业风险与对冲

已确认是 Always Free 实例。需要正视：甲骨文有闲置资源回收政策；账号被无预警封禁的案例不少；**没有任何 SLA**。

**用它跑付费客户的生产系统是真实的商业风险。** 但不必现在就换——**用架构对冲，把「随时能迁走」做进系统**：

1. **数据库容器化**（已定）—— 迁移就是拷贝 `/www/geo-data/pgdata` + 同 tag 启动
2. **每日 `pg_dump` 异地备份到 OSS**，不存本机 —— 实例没了备份还在
3. **部署步骤全部脚本化** —— 新机器半天能恢复
4. **截图等资产全在对象存储** —— 与实例解耦

**建议节奏**：开发和前几个客户用 Always Free；**客户数上来、收入稳定后升级为付费实例**（甲骨文付费实例稳定性正常），或迁至国内云（同时解决跨境延迟）。

> 实例被回收的处置流程见《运维手册》§3.11 与 §5.4。

---

## 6. 跨境部署的三个架构影响

### 6.1 跨境回调不可靠 → 轮询为主

模力指数在国内，回调到新加坡，**跨境 HTTP 回调丢失率明显高于境内**。

**架构定为「轮询为主、回调为加速」：**
- 轮询间隔 **3 分钟**
- 所有已提交任务有完整状态机和超时重查，**系统正确性不依赖回调到达**
- 回调保留（到了更快出结果），但只当优化
- ⚠️ 需确认 `/task/status` 是否计费；若计费则调整策略

### 6.2 国内访问延迟

新加坡 ↔ 中国大陆延迟约 60–100ms，高峰期可能丢包。缓解：

- **前端 SPA** —— 首屏后交互在本地状态完成，不用每次点击都跨境往返
- 静态资源挂 **Cloudflare 免费 CDN**
- **API 避免瀑布式请求** —— 一页一次聚合请求，而非 5 个串行（5 × 100ms = 半秒起步）
- 列表分页 + 服务端聚合，不把计算搬前端

### 6.3 备案与合规

- **不需要 ICP 备案**，省一道手续；代价是只能用境外 CDN
- **数据合规**：GEO 监测数据是公开的 AI 回答，不是个人信息，风险低。但**若存客户方联系人姓名、手机号，就涉及个人信息出境**。建议客户账号只存邮箱 + 密码哈希

### 6.4 一个反向优势：可直连境外大模型

服务器在新加坡**可以直连 OpenAI / Anthropic 等境外模型 API，不需要代理**——国内服务器要用得绕一圈。调用国内模型有跨境延迟，但后台异步任务不敏感，**建议一律非流式调用**（跨境长连接流式不稳定）。

---

## 7. Redis 安全配置（必须）

宝塔安装的 Redis 部分版本默认**无密码 + 监听 0.0.0.0**。这是最经典的入侵路径（未授权访问 → 写 crontab → 挖矿木马），公网 IP 通常几小时内被扫到。

```ini
bind 127.0.0.1
requirepass <强随机密码>
rename-command CONFIG ""
rename-command FLUSHALL ""
maxmemory 1gb
```

**关键：Redis 同时作为 Celery broker 和缓存时，淘汰策略会静默吃掉排队中的任务。**

- **DB 0 = Celery broker**，`maxmemory-policy noeviction`
- **DB 1 = 缓存**，应用层显式设 TTL

**绝不能用 `allkeys-lru`** —— 高峰期静默丢任务，极难排查。

---

## 8. 调度设计：计划任务只入队，绝不执行

```
宝塔计划任务（每天 02:00）
  └─ flock 防重入 → python -m app.cli enqueue --tier=core
        │  查出今天该跑的 (问题 × 平台 × 模式)，按 50 prompts/批
        │  写入 Redis 队列，立即退出
        ↓
   Celery Worker（Supervisor 常驻）
     └─ 消费队列 → 调 API 提交（consumerTaskId 幂等）→ 写 pending 表
           ↓
   轮询任务（每 3 分钟）★ 跨境部署下的主路径
     └─ 扫 pending → 查 status → 完成则拉 result
          → 解析入库 → 流式转存截图到 OSS
   回调端点（加速路径，可能丢失）
     └─ 收到即标记 + 入队，立即返回 200
```

> ✅ 服务器时区已改为 `Asia/Shanghai`（甲骨文默认 UTC）。**混用时区是排查故障时最常见的坑。**

### 计划任务清单

以下命令前缀均为 `cd /www/wwwroot/geo && ./venv/bin/python -m app.cli`，心跳地址的环境变量名在括号里（§13.1）。**M7 起这张表与 `app/core/schedule.py` 逐项一致（测试核对），服务器上 `python -m app.cli crontab` 打印可照抄的条目**：全部外层加 `flock -n`（重叠执行的那一次直接跳过，见下方「三个坑」①）、用绝对路径（②）。宝塔面板不收 cron 表达式：`python -m app.cli crontab --baota` 按「添加任务」表单逐条打印（执行周期已换算成宝塔的选法，「周一、周四」「每月 1、15 日」已拆成两条、脚本内容相同；测试保证清单里每一条都换得了）。**其中 7 个依赖检测数据源**（四个入队、余额检查、每日对账、归因预生成兜底）：模力指数适配器接入（B-02）前一跑就失败（M7 在空库上逐个实跑），`crontab` 输出里把它们整行注释掉，`preflight` 也不要求它们的心跳；接入后重新生成再加。

| 任务 | 频率 | 命令（心跳变量） |
|---|---|---|
| 核心层入队 | 每天 02:00 | `enqueue --tier core`（`HEARTBEAT_URL_ENQUEUE_CORE`） |
| 对照组入队 | 每天 02:30（与核心层错开） | `enqueue --tier control`（`..._ENQUEUE_CONTROL`） |
| 重要层入队 | 周一、周四 03:00 | `enqueue --tier important`（`..._ENQUEUE_IMPORTANT`） |
| 长尾层入队 | 每月 1、15 日 04:00 | `enqueue --tier longtail`（`..._ENQUEUE_LONGTAIL`） |
| **待完成任务轮询** | **每 3 分钟**（主路径，非兜底） | `poll`（`HEARTBEAT_URL_POLL`） |
| 截图补传与堆积检查 | 每天 06:00 | `sweep-screenshots`（`..._SWEEP_SCREENSHOTS`） |
| 卡住的异步任务清扫 | 每 5 分钟 | `sweep-jobs`（`..._SWEEP_JOBS`） |
| API 余额检查 | 每 6 小时 | `check-balance`（`..._CHECK_BALANCE`） |
| 每日费用对账 | 每天 09:00 | `reconcile`（`..._RECONCILE`） |
| 指标类告警评估 | 每天 09:30 | `evaluate-alerts`（`..._EVALUATE_ALERTS`）：提及率骤降（显著性判定）、负面新增与负面率、竞品反超、服务期到期（M3）；已终止客户的数据保留期到期（M6：截止前 14 / 7 / 1 天、截止后每天，不自动删除） |
| 归因预生成兜底 | 每天 07:30 | `generate-attributions`（`..._GENERATE_ATTRIBUTIONS`）：补齐前一天没补算的判定、重试失败的归因；已成功的不再调用（M3） |
| 数据库备份 | 每天 05:00 | `bash scripts/backup.sh`（`..._BACKUP`，§11） |
| 磁盘水位检查 | 每天 08:00 | 宝塔监控 |
| **月度分区创建** | 每月 25 日 04:30（**失败告警 critical**；用迁移角色执行，不能用 `geo_app`） | `create-partitions`（`..._CREATE_PARTITIONS`） |
| 计划发布提醒 | 每 10 分钟 | `publish-reminders`（`..._PUBLISH_REMINDERS`）：到点的排期推一次提醒（企微 / 飞书，同一条只推一次）；过点 24 小时还没回填链接的再推一次并进总览待办。半自动发布不由系统代发，只提醒（M4）。先用条件 UPDATE 认领再推送，重叠执行不会重复推；`--workspace <id>` 只处理一个客户 |
| 告警推送失败重推 | 每 10 分钟 | `retry-alerts`（`..._RETRY_ALERTS`）：high / critical 级、全部渠道都没推成功的告警重推，最多 3 次（M5） |
| 定时起草复盘报告 | 每天 06:30 | `schedule-reports`（`..._SCHEDULE_REPORTS`）：按客户的报告周期（「交付与白标」页设置），最近一个完整周期（上周一至周日 / 上个月）还没有报告的品牌就起草——所以周一起草上周、1 日起草上月，漏跑一天第二天补上，重复跑不会多起草；**只起草不发布、不推送**，起草完给我们自己的告警渠道发一条「待审阅」提醒（M5） |
| 过期导出包清理 | 每天 05:30 | `purge-exports`（`..._PURGE_EXPORTS`）：客户数据导出包只保留 7 天，过期的删文件、记录留着（M6） |
| 旧分区归档 | 每月 2 日 03:30 | `archive-partitions`（`..._ARCHIVE_PARTITIONS`）：12 个月以前的分区按客户导出到对象存储、读回校验、登记，打印删除 SQL 并发一条提醒；**删除由人用迁移角色执行**（《运维手册》§5.3）。外层加 flock，与备份错开（M6） |
| 日志清理 | 每周（logrotate 留 7 天） | 系统 logrotate |

> 入队、轮询这些命令只负责**投递**，真正的提交、轮询、拉取、截图转存都在 Worker 里执行。Worker 没起来时命令照样成功，但任务会堆在队列里——每天早上看「今日任务进度」与 pending 超时数（《运维手册》§1）。

### 三个坑

**① 重叠执行 = 重复提交 = 重复扣费**

```bash
/usr/bin/flock -n /tmp/geo_enqueue_core.lock -c \
  "cd /www/wwwroot/geo && /www/wwwroot/geo/venv/bin/python -m app.cli enqueue --tier=core"
```

配合确定性 `consumerTaskId`（`{workspace_id}-{brand_id}-{run_date:YYYYMMDD}-{tier}-{batch_seq}`，手动补跑追加 `-m{n}`）作为第二道幂等。**必须带 `brand_id`**，否则同一客户多个品牌同日同 tier 会撞 ID、后一个被静默丢弃。完整规则见《数据库设计》§4 `provider_task`。

**② 执行环境不同** —— 宝塔 cron 的 PATH 与 SSH 登录时不同。用绝对路径 + 显式 venv python，不依赖 `source activate`，`.env` 在代码里显式加载。

**③ 失败无告警** —— 宝塔计划任务失败只写日志。**脚本内部必须 try/except → 推企微/飞书**，否则入队脚本静默失败可能一周后才发现。

---

## 9. 安全清单

甲骨文有**两层防火墙**：云控制台安全列表（Security List / NSG）和实例内 iptables。**两层都要放行，只开一层就是经典的「端口开了却连不上」。**

- [ ] 云安全列表 + 实例 iptables 都只放行 80 / 443 / SSH
- [ ] 宝塔面板端口改默认值，开 IP 白名单 + 面板 SSL
- [ ] SSH 改端口 + 密钥登录，禁用密码
- [ ] PostgreSQL、Redis 只绑 `127.0.0.1`
- [ ] 关闭 phpMyAdmin 等无关组件
- [ ] `.env` 权限 600
- [ ] **首次部署实测 OSS**：开发环境连不到 OSS，截图上传与签名 URL 走 OSS 的 S3 兼容接口（boto3，SigV4），只做了单元层面的验证。上线前用真实凭证跑一次截图转存（`sweep-screenshots`）并打开签出的链接；`OSS_REGION` 按阿里云 S3 兼容文档核对。**M6 起还要用到列举、删除与分片上传**：在「客户数据」页给一个测试客户发起一次导出并下载（分片上传与流式读取），再等它过期或手动跑 `purge-exports`（删除）。应用的 RAM 子账号要有 `oss:ListObjects`、`oss:DeleteObject`；客户端只在接口要求时才加 CRC32 校验（boto3 1.36 起默认每个请求都加，不少 S3 兼容服务不认），批量删除接口不被接受时会逐个删
- [ ] **导出打包的临时空间（M6）**：客户数据导出在 Worker 所在机器的系统临时目录里先写完整个 ZIP 再上传，含截图的包可能上 GB；磁盘水位告警（§13）之外，发起含截图的导出前看一眼剩余空间
- [ ] **OSS 截图桶、备份桶都设为私有**（禁止公共读写）；应用与备份各用一个 RAM 子账号，只给最小权限（截图访问方式见《技术方案》§5，备份见 §11.1）
- [ ] 回调路径不写任何日志（§10）
- [ ] `.env` 中 `MFA_ENCRYPTION_KEY`、`BACKUP_AGE_RECIPIENT`（备份公钥）已配置；**备份私钥不在服务器上**
- [ ] **大模型（M3）**：`.env` 配 `ANTHROPIC_API_KEY`（或国内模型的 `LLM_OPENAI_COMPAT`），生产环境不能用 Mock（配成 mock 启动即失败）；部署后 `python -m app.cli sync-prompts` 导入 prompt 基线、`python -m app.cli llm-smoke` 冒烟（每个路由各调一次，打印模型、耗时、token 与成本；会产生极少量费用）。`system_setting.llm_prices` 里的汇率按实际修正
- [ ] **向量检索（M4）**：`LLM_OPENAI_COMPAT` 里加一个 embedding 服务的配置（推荐百炼，配置名用 `bailian`，地址填百炼的 OpenAI 兼容地址），`.env` 设 `EMBEDDING_PROVIDER=bailian`、`EMBEDDING_MODEL=text-embedding-v3`。不配也能用，知识库检索退化为关键词匹配。配好后跑 `llm-smoke`（含一次 embedding 调用），再跑 `python -m app.cli reembed` 给已有知识库补向量。`llm_prices` 里 embedding 的配置名与模型要与这里一致，否则成本记不上
- [ ] **联网搜索（M4）**：方向分析用 Claude 的服务端联网搜索，Anthropic 控制台的组织设置里有联网搜索的开关，确认它处于启用状态（被关闭时方向分析会失败并提示原因）；按次计费，每次分析最多 5 次
- [ ] **告警与报告推送（M5）**：飞书机器人开了签名校验的，`.env` 配 `ALERT_FEISHU_SECRET`；邮件渠道配 `SMTP_HOST`、`SMTP_PORT`、`SMTP_USER`、`SMTP_PASSWORD`、`SMTP_FROM`、`SMTP_TLS`（`ssl` 或 `starttls`）与 `ALERT_EMAIL_TO`（我们自己收告警的邮箱）。配好后 `python -m app.cli alert-test` 逐个渠道发测试消息，返回里看到每个渠道 `ok` 才算通；再停掉一个计划任务，确认外部心跳服务发出告警（《运维手册》告警链路实测清单）。客户侧的群机器人与邮箱在管理端按客户配置，不放 `.env`；推送里的登录链接用 `PUBLIC_BASE_URL`。**`SMTP_FROM` 的显示名会出现在客户的收件箱里**（报告推送与告警共用一个发件人）：写成交付品牌或中性名称，不写系统名。**M5 之前的版本会把 webhook 完整地址写进日志**：已配过 webhook 的服务器换一个新机器人地址并清理旧日志（《运维手册》§3.15）
- [ ] 定期检查宝塔面板安全更新

---

## 10. Nginx 与回调端点

```
/            → Vue SPA 静态文件（history 模式 fallback）
/api/        → 127.0.0.1:8000
/hook/mlzs/  → 127.0.0.1:8000
```

**回调端点公网暴露，三层防护**：

1. **密钥校验** —— 路径带 32 位随机串或验签。无校验的回调端点 = 给任何人一个往数据库写脏数据的入口
2. **幂等** —— 同一 `taskId` 重复回调不重复处理
3. **限流** —— Nginx `limit_req` 兜底

**必须快速返回 200 并异步处理** —— 跨境链路下同步处理极易超时。

```nginx
# http 块
limit_req_zone $binary_remote_addr zone=geo_hook:10m rate=10r/s;   # 按供应商实际回调频率调整

# server 块
location ^~ /hook/mlzs/ {
    access_log off;                  # 路径里含密钥，不能落进访问日志
    limit_req zone=geo_hook burst=20 nodelay;
    proxy_pass http://127.0.0.1:8000;
}
```

**回调密钥不能出现在任何日志里**——密钥在 URL 路径里，而几乎所有组件默认都会记录 URL：

- Nginx：上面的 `access_log off`
- uvicorn：关闭访问日志（`--no-access-log`），请求日志由应用自己的结构化日志记，`/hook/` 只记 `taskId` 不记路径
- Sentry：`before_send` 中把 URL 里的密钥替换成 `***`
- **轮换**：应用同时接受新旧两个密钥 → 在模力指数后台改回调地址 → 确认新地址收到回调后移除旧密钥
- 若供应商支持请求头签名（待确认事项 #5），改用签名校验，路径不再带密钥

### 10.1 前端托管（I-02：无 Node 常驻进程）

构建在开发机或 CI 上做（`cd web && npm ci && npm run build`），只把 `web/dist/` 传到服务器；ARM 服务器上直接构建也可以（§4.3）。

```nginx
# server 块（与上面的 /hook/ 同一个 server）
root /www/wwwroot/geo/web/dist;

gzip on;
gzip_types text/css application/javascript application/json image/svg+xml;

# 文件名带内容哈希，可以长缓存；index.html 不缓存，发版后立即生效
location ^~ /assets/ {
    expires 1y;
    add_header Cache-Control "public, immutable";
}
location / {
    try_files $uri $uri/ /index.html;          # history 路由：刷新任意页面都回到 SPA
    add_header Cache-Control "no-cache";
    add_header Content-Security-Policy "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'";
    add_header X-Content-Type-Options nosniff;
    add_header Referrer-Policy strict-origin-when-cross-origin;
}
# 客户视图是独立入口（M5）：/c/* 都交给 client.html。location 里写了 add_header，server 级的就不再继承，安全头要重写一遍
location ^~ /c/ {
    try_files $uri /client.html;
    add_header Cache-Control "no-cache";
    add_header Content-Security-Policy "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'";
    add_header X-Content-Type-Options nosniff;
    add_header Referrer-Policy strict-origin-when-cross-origin;
}
location = /c { return 301 /c/; }
location ^~ /api/ {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 12m;                  # 知识库上传单个文件上限 10 MB（M4），留出表单开销；默认 1m 会直接 413
}
```

- **照抄版本**：上面两段合在 `deploy/nginx-site.conf`（测试核对与本节逐条一致），宝塔里怎么粘见《运维手册》§7.7；`root` 由宝塔的「网站目录」管，不在粘贴段里
- **除了 `/` 都带 `^~`**：宝塔的站点配置自带按扩展名匹配的正则 location（图片 30 天、`.js` / `.css` 12 小时），Nginx 里正则优先于普通前缀。实测不带 `^~` 时 `/assets/*.js` 的缓存变成 12 小时，`/api/…/x.png` 被当成静态文件去找（Nginx 自己 404，请求到不了 API）；带上之后正则插不到这几段前面。`/` 不带，宝塔禁止访问 `.env`、`.git` 等的正则仍然生效
- 首屏体积：主包约 44 KB（gzip），每个页面 1–4 KB，按路由懒加载；一个页面一到两个聚合请求（I-01）
- **客户视图（M5）**：`dist/client.html` 是第二个入口，客户访问 `/c/`（登录 `/c/login`）。部署 M5 时 Nginx 必须加上面的 `location /c/`，否则客户刷新页面会落到管理端的 `index.html`（不会泄露数据——管理端接口对客户账号一律 403——但客户会看到管理端的登录页）
- 刷新页面时用 HttpOnly Cookie 换 Access Token，Cookie 限定 `/api/auth` 路径、`SameSite=Strict`，前端和接口必须同域
- `style-src 'unsafe-inline'`：组件用了行内 style 属性（图表的宽度与颜色），脚本仍然只允许同源

---

## 11. 目录与备份

```
/www/wwwroot/geo/
├── app/          # FastAPI + Celery + CLI
├── scripts/      # backup.sh、check_privileges.sql、idor_test.py
├── web/dist/     # Vue 构建产物，Nginx 托管
├── venv/
├── logs/
└── .env          # 权限 600
/www/geo-data/
├── docker-compose.yml
├── .env          # PG_PASSWORD，权限 600
└── pgdata/       # PostgreSQL 数据卷（迁移时打包此目录）
/www/backup/      # 加密后的 pg_dump 输出，上传后清理
```

宝塔计划任务每天 05:00 执行 `bash /www/wwwroot/geo/scripts/backup.sh`，脚本做四件事：

1. `pg_dump -Fc` 经 age 公钥加密写入 `/www/backup/`（先写 `.partial`，完整写完才改名；`set -euo pipefail`）
2. `.env`、`/www/geo-data/` 下的配置、Nginx 站点配置打包后同样加密（里面全是密钥）
3. 用 **ossutil** 上传到备份专用 bucket，成功后删除本地文件
4. 开始 / 成功 / 失败分别向外部心跳报到（§13.1）
5. 跑完写一条备份记录（`python -m app.cli record-backup`，成功带文件名与大小，失败带出错的步骤；M4）：系统管理的「备份与演练」页（H-17）据此显示最近备份与连续失败，失败记录触发 `backup_failed` 告警。写记录失败不影响备份本身，外部心跳仍是兜底

上传用阿里云官方的 ossutil（有 arm64 版本），而不是应用代码：备份凭证只存在 ossutil 自己的配置里，应用进程不持有。OSS 侧保留 30 天由 bucket 规则负责（§11.1）。脚本的正常与失败路径已用桩命令实测（2026-10-12）。

### 11.1 备份加密与防删

备份里有全部客户数据、密码哈希、加密后的 MFA 密钥。两个要防的场景：**OSS 被拖库**、**服务器被入侵后连备份一起删掉**。

- **加密**：用 age 公钥加密（`apt install age`）。**服务器上只有公钥**，私钥离线保存两份（密码管理器 + 离线介质）。服务器或 OSS 任一泄露都拿不到明文。私钥丢了 = 所有备份作废，所以每月恢复演练必须真的用私钥解一次
- **防删**：备份单独一个 bucket、单独一个 RAM 子账号（只配置给服务器上的 ossutil），权限**只有 `oss:PutObject`**——服务器能写不能读、不能删。首次部署时实测一次上传：若该版本 ossutil 还需要别的只读权限，按报错最小化补充，不要直接给整桶读写
- **不可篡改**：备份 bucket 开启**合规保留策略（WORM）30 天**（按控制台提示完成锁定，未锁定的策略不生效）。保留期内任何人（包括主账号）都删不掉、改不了
- **过期清理**交给 bucket 生命周期规则（31 天后删除），服务器上的脚本不需要、也不应该有删除权限

> 《技术方案》§5「不要设生命周期规则」指的是截图桶的存储类型转换，不适用于备份桶。

⚠️ **每月做一次恢复演练** —— 没验证过恢复流程的备份不算备份。具体步骤见《运维手册》§5.2。

---

## 12. 多租户隔离验证

1. 应用层统一作用域注入 `get_scoped_session(workspace_id)`，任何 endpoint 拿不到裸 session
2. Postgres RLS 兜底（**必须 `FORCE ROW LEVEL SECURITY` + 非 owner 角色连接**）
3. **自动化越权测试脚本** —— 客户 A 的 token 遍历所有端点请求客户 B 的资源，断言全部 403/404/空，任一返回数据即阻断部署。脚本前置步骤先跑《数据库设计》§5.1 权限自检（geo_app 不得持有任何分区子表权限，否则可直查子分区绕过 RLS）

**每次部署前必须跑通。** M7 起由部署脚本 `deploy/deploy.sh` 自动执行：在与 `geo-pg` 同一镜像的临时容器里建库、迁移到最新后跑，不碰生产库与生产角色；测试不读项目根目录的 `.env`（那是生产配置），失败即停、退回原版本（《运维手册》§4.1）。

---

## 13. 监控

- 宝塔自带负载监控够用
- 补充告警：磁盘水位、Redis 内存、PG 连接数、**Celery 队列积压**、**pending 任务超时数**（跨境回调丢失的直接信号）
- Sentry 接入 FastAPI 和 Celery
- 加一个**境内节点的外部 Uptime 监控** —— 跨境线路波动在服务器上看不到

### 13.1 外部心跳（死信开关）

所有告警都从这台服务器发出。**服务器宕机、或者计划任务根本没执行时，不会有任何告警**——这正是最危险的情况。

做法：每个计划任务跑完后 ping 一个外部心跳服务（如 Healthchecks.io，免费额度够用），超过「周期 + 宽限」没收到 ping，由外部服务发告警（邮件 / 企微机器人 webhook）。

每个带心跳的计划任务一行（M7 起与 `app/core/schedule.py` 逐项一致，测试核对；`python -m app.cli crontab` 的注释里也带着宽限）。在心跳服务里每个任务建一个检查：周期填同一个 cron 表达式、时区 Asia/Shanghai，宽限按下表，ping 地址写进 `.env` 对应的 `HEARTBEAT_URL_*`。

| 任务 | 周期 | 宽限 |
|---|---|---|
| 核心层入队 | 每天 02:00 | 2 小时 |
| 对照组入队 | 每天 02:30 | 2 小时 |
| 重要层入队 | 周一、周四 03:00 | 2 小时 |
| 长尾层入队 | 每月 1、15 日 04:00 | 2 小时 |
| 待完成任务轮询 | 每 3 分钟 | 15 分钟 |
| 截图补传与堆积检查 | 每天 06:00 | 2 小时 |
| 卡住的异步任务清扫 | 每 5 分钟 | 15 分钟 |
| API 余额检查 | 每 6 小时 | 1 小时 |
| 每日费用对账 | 每天 09:00 | 2 小时 |
| 指标类告警评估 | 每天 09:30 | 2 小时 |
| 归因预生成兜底 | 每天 07:30 | 2 小时 |
| 数据库备份 | 每天 05:00 | 2 小时 |
| 月度分区创建 | 每月 25 日 04:30 | 1 天 |
| 计划发布提醒 | 每 10 分钟 | 30 分钟 |
| 告警推送失败重推 | 每 10 分钟 | 30 分钟 |
| 定时起草复盘报告 | 每天 06:30 | 2 小时 |
| 过期导出包清理 | 每天 05:30 | 2 小时 |
| 旧分区归档 | 每月 2 日 03:30 | 1 天 |

- CLI 入口统一包装：开始时 ping `/start`，成功 ping 一次，失败 ping `/fail`（同时走本机告警）。心跳 URL 放 `.env`
- Uptime 监控回答"服务还活着吗"，心跳回答"该跑的任务跑了吗"，两者都要有

---

*2026-09-09 · 故障处置见《运维手册》 · 配套《技术方案》《数据库设计》《开发执行方案》*