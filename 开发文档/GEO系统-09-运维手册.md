# GEO 系统 · 运维手册（Runbook）

> 《部署与运维方案》讲"怎么配"，本文讲"**出事了怎么办**"。
> 每个场景一套可执行检查清单，按顺序照做。
> 环境：甲骨文新加坡 · ARM64 · Always Free · 宝塔 · Ubuntu 24.04
> 更新于 2026-10-10（修正 §3.6 建分区命令；§3.10 连接耗尽排查；逻辑恢复时重建 `geo_app` 角色；备份改为加密 + 防删后的恢复流程；新增 §3.12 心跳缺失、§3.13 owner 无法登录）。2026-10-15（M3）：日常检查与手动重跑改用「系统管理」页面；告警速查表补竞品反超、负面新增、补算失败；新增 §3.14 大模型调用失败；部署时导入 prompt。2026-10-19（M5）：新增 §3.15 告警推送不到与告警链路实测清单；速查表补服务期已过期。2026-10-20（M5 第 6 批）：新增 §3.16 客户收不到报告推送、导出超限与审计日志。2026-10-26（M7）：新增 §7 首次部署，按宝塔面板逐步写明在哪做（面板 / 命令 / 控制台）；§0 补宝塔里看什么；§5.2 逻辑恢复补 `plan_cache_mode`。M1 上线后应根据实际踩坑补充。

---

## 0. 环境速查

```
项目目录     /www/wwwroot/geo/
数据库卷     /www/geo-data/pgdata/
compose 文件 /www/geo-data/docker-compose.yml
备份目录     /www/backup/
日志         /www/wwwroot/geo/logs/
容器         geo-pg
进程（Supervisor）  geo-api / geo-worker
时区         Asia/Shanghai（甲骨文默认 UTC，已改）
```

**首次部署**（从零到上线，按宝塔面板写）见 §7；以后每次升级见 §4.1。

**在宝塔面板里看什么**

| 想看 | 在哪 |
|---|---|
| 应用、Worker、部署日志 | 「文件」→ `/www/wwwroot/geo/logs/`：`app.log`、`worker.log`、`deploy.log` |
| 计划任务每次的输出 | 「计划任务」→ 每条的「日志」（失败原因先看这里；「执行」可立即跑一次） |
| 数据库容器 | 「Docker」→ 容器 → `geo-pg`：状态与日志 |
| Nginx 访问与错误日志 | 「网站」→ 站点 →「日志」（回调路径 `/hook/` 不记） |
| 负载、磁盘、内存 | 「首页」与「监控」 |

**最常用的五条命令**

```bash
docker compose -f /www/geo-data/docker-compose.yml ps      # 数据库状态
supervisorctl status                                        # API/Worker 状态
tail -f /www/wwwroot/geo/logs/app.log                       # 应用日志
docker exec -it geo-pg psql -U postgres -d geo              # 进数据库
df -h && free -h                                            # 磁盘与内存
```

---

## 1. 日常检查

### 每天早上（5 分钟，先于运营 SOP）

```bash
# 一条命令看全貌
supervisorctl status && \
docker compose -f /www/geo-data/docker-compose.yml ps && \
df -h / && free -h
```

然后打开管理端首页「跨客户总览」：

- [ ] **今日任务进度** —— 顶部全局条，应为 100%（如 `330/330`），有失败会单独标出；未达标看 §3.1
- [ ] **pending 超时任务** —— 总览「待办」里的「超时任务」应为空，非空看 §3.1
- [ ] **API 余额** —— 顶部全局条（owner 可见）显示余额与约可用天数；出现「提交已暂停」看 §3.3 / §3.1
- [ ] **客户健康状态** —— 总览每行的状态：红色写明原因（数据断档 / 提及率显著下滑 / 负面率超阈值），先排除数据问题（§3.9）
- [ ] **外部心跳面板** —— 全部任务为绿，否则看 §3.12
- [ ] **系统管理 → 任务与队列**（M3）—— 失败任务、pending 超时两块应为空；Worker 队列积压应接近 0（积压不降说明 Worker 停了，看 §3.1）

> 管理端打不开、或要在服务器上直接确认时，用命令看：
>
> ```bash
> # 今日任务进度：按状态计数，应全部为 completed
> docker exec -it geo-pg psql -U postgres -d geo -c "
> SELECT status, count(*), sum(subtask_count) AS calls FROM provider_task
> WHERE run_date = CURRENT_DATE GROUP BY status;"
> # pending 超时任务数：应为 0
> docker exec -it geo-pg psql -U postgres -d geo -c "
> SELECT count(*) FROM provider_task
> WHERE status IN ('submitted','processing','timeout') AND timeout_at < now();"
> # API 余额与可用天数（同时会按需告警 / 暂停 / 自动恢复）
> cd /www/wwwroot/geo && ./venv/bin/python -m app.cli check-balance
> ```

### 每周

- [ ] 昨日备份文件存在且大小合理（`ls -lh /www/backup/`）
- [ ] 磁盘水位 < 75%
- [ ] 对账差异 < 1%（`SELECT * FROM reconciliation_log ORDER BY stat_date DESC LIMIT 7;`）；顺带看「系统管理 → 成本与服务费」有没有标红（亏钱）的客户
- [ ] 抽检检测结果的提及判定准确性：「系统管理 → 跨客户校正队列」一次抽全部在服客户（M3），一屏一条，判定对按 Enter，错了按数字 / 字母改完再 Enter（`?` 看全部快捷键）；各品牌「人工校正」页看准确率与按周趋势，提及判定要求 > 90%，某平台连续几周偏低就在数据源页登记、考虑加一层本地复核
- [ ] 失败任务队列已清空

### 每月

- [ ] **确认下月分区已建**（⚠️ 漏了会导致当天所有写入失败）
- [ ] **做一次恢复演练**（§5.2）——没验证过的备份不算备份
- [ ] 检查宝塔面板与系统安全更新
- [ ] 复核各客户配额与实际消耗

---

## 2. 告警响应速查表

| 告警 | 严重度 | 首先做 | 详见 |
|---|---|---|---|
| API 余额不足 | 🔴 critical | 立即充值，确认未转负 | §3.3 |
| 分区创建失败 | 🔴 critical | 手动建分区 | §3.6 |
| 数据库不可用 | 🔴 critical | 查容器状态 | §3.5 |
| 磁盘 > 85% | 🔴 critical | 清日志和备份 | §3.7 |
| 备份失败 | 🟠 high | 手动备份一次 | §5.1 |
| pending 超时 > 10 | 🟠 high | 查跨境链路 | §3.1 |
| 任务失败率 > 10% | 🟠 high | 看错误码分布 | §3.2 |
| 客户配额触顶 | 🟡 medium | 按 quota_action 处理 | §3.4 |
| 提及率骤降（已过显著性判定） | 🟠 high | **先排除数据问题再当业务问题** | §3.9 |
| 截图转存堆积 | 🟡 medium | 查 OSS 凭证与网络 | §3.8 |
| 竞品反超 / 负面提及新增 / 负面率超阈值 | 🟡 medium | 先排除数据问题，再到「竞品与口碑」看是谁、哪个负面词，可一键转内容任务 | §3.9 |
| 本地模型补算失败 | 🟡 medium | `llm-smoke` 看大模型是否可用 | §3.14 |
| 服务期即将到期 | 🟡 medium | 联系客户续约 | — |
| 服务期已过 N 天，仍在监测 | 🟠 high | 续约就改服务期；不续就在「客户与套餐」改为暂停或终止（系统不会自动暂停，每天提醒到改状态为止） | — |
| 数据保留期还剩 N 天 | 🟢 low | 已终止的客户：到「客户数据」页先导出交给客户；要延长就改保留天数 | §3.17 |
| 数据保留期今天到期 / 已过 N 天 | 🟡 medium | 先导出、下载交给客户，再删除客户数据（系统不会自动删除，每天提醒到删除为止） | §3.17 |
| 排期 #n 到点 | 🟢 low | 提醒运营到「发布排期」页复制正文发出、回填链接 | — |
| 排期 #n 过点 24 小时未回填 | 🟡 medium | 问运营是否已发：已发就补回填（发布时间填实际时间），没发就改期或取消。不回填就不进引用追踪 | — |
| **心跳缺失**（外部服务发出） | 🔴 critical | 先确认服务器是否在线，再看是哪个任务没跑 | §3.12 |

> **一条通用原则：业务指标异常时，先排除数据管道故障，再当成业务变化。** 提及率突然掉到 0，多半是任务没跑，不是客户品牌一夜消失。

---

## 3. 故障处置

### 3.1 任务卡在 pending / 结果拿不到

**跨境部署下这是最常见的问题。**

```bash
# ① 看卡了多少、卡在哪一步（submitting 超过 5 分钟会被轮询周期自动改回 pending 并按提交超时处理）
docker exec -it geo-pg psql -U postgres -d geo -c "
SELECT status, count(*), min(submitted_at) AS oldest
FROM provider_task
WHERE run_date >= CURRENT_DATE - 1
GROUP BY status;"

# ② 看 Worker 活着没
supervisorctl status geo-worker
tail -100 /www/wwwroot/geo/logs/worker.log

# ③ 看队列是否积压
docker exec -it geo-pg psql -U postgres -d geo -c "
SELECT count(*) FROM provider_task
WHERE status IN ('submitted','processing')
  AND last_polled_at < now() - INTERVAL '10 minutes';"

# ④ 手动测一次跨境连通性
curl -o /dev/null -s -w "%{http_code} %{time_total}s\n" \
  https://business-api.molizhishu.com/api/business/monitor/task/status/test
```

**判断与处置**

| 现象 | 原因 | 处置 |
|---|---|---|
| Worker 挂了 | 进程崩溃 | `supervisorctl restart geo-worker` |
| Worker 活着但不轮询 | 计划任务没跑 | 检查宝塔计划任务日志，手动执行一次 |
| 轮询在跑但一直 processing | 供应商侧还在处理 | 等待；超 30 分钟走超时兜底 |
| curl 超时 / 高延迟 | 跨境线路波动 | 等待恢复；持续则考虑加境内中转 |
| 401 错误 | Token 过期 | 更新 `.env` 后重启 API 和 Worker，再执行 `python -m app.cli resume-submission`（鉴权失效触发的提交暂停**不会自动解除**） |

**手动重跑**：管理端「系统管理 → 任务与队列」→ 失败任务 → 重试（可多选批量）；某客户某层立即再跑一轮用同页的「手动入队」（M3）。管理端打不开时用 CLI：

```bash
cd /www/wwwroot/geo && ./venv/bin/python -m app.cli retry-task --id <task_id>
```

`retry-task` 会自己判断怎么重试：

- **已拿到供应商任务号**（timeout / dead / 部分子任务失败）→ 重新轮询拉取，**不会重复提交、不会重复扣费**
- **还没提交成功**（提交失败、`submit_timeout_unverifiable`）→ 沿用原 `consumerTaskId` 重新提交。`submit_timeout_unverifiable` 的任务**先到供应商后台确认那次请求没有扣费**再重试
- 想对某品牌的某一层额外再跑一轮（会产生费用）：`python -m app.cli enqueue --tier core --manual --brand <brand_id>`

> ⚠️ **绝不要用 `docker exec` 直接改数据库把任务状态改成 completed**。结果没拉回来就标完成，数据会永久缺失且无人察觉。

### 3.2 任务失败率升高

```bash
docker exec -it geo-pg psql -U postgres -d geo -c "
SELECT error_code, count(*), max(error_message)
FROM provider_task
WHERE run_date >= CURRENT_DATE - 1 AND status IN ('failed','dead')
GROUP BY error_code ORDER BY 2 DESC;"
```

| 错误码 | 含义 | 处置 |
|---|---|---|
| `400001` | 参数校验失败 | **代码 bug**，不要重试，看日志定位后修复 |
| `400002` | 超出数量上限 | **分批逻辑有 bug**，检查是否 >50 |
| `401001` | Token 失效 | 更新 Token，重启服务，再 `python -m app.cli resume-submission` |
| `500001` | 供应商内部错误 | 指数退避重试；持续则联系供应商 |
| `submit_timeout` | 提交超时 | 系统下个轮询周期会先按 `consumerTaskId` 查，查到就补记，**不用管** |
| `submit_timeout_unverifiable` | 提交超时且供应商不支持按 ID 查询 | **先到供应商后台确认是否已扣费**，没扣再 `retry-task` |

> ⚠️ **超时不等于失败。** 盲目重试会重复扣费。系统已有幂等保护，但手动重试时也要遵守这条。

### 3.3 API 余额不足（全线停摆）

**这是最高优先级故障——余额转负后所有检测停止。**

1. 立即充值
2. 确认恢复：执行一次余额检查，余额为正时**自动解除提交暂停**（不用等下一个 6 小时周期）：

```bash
cd /www/wwwroot/geo && ./venv/bin/python -m app.cli check-balance
```

3. 暂停期间入队的任务一直留在 `pending`，解除后下一个轮询周期自动提交，**不用补跑**。只有入队本身没跑（比如服务器也挂了）才需要补入队；重复入队是幂等的，已存在的任务会跳过：

```bash
cd /www/wwwroot/geo && ./venv/bin/python -m app.cli enqueue \
  --tier=core --run-date=2026-09-09
```

4. **复盘为什么没提前告警**：检查 `alert_rule` 里余额阈值是否被调低或停用

> **预防**：余额阈值设为「够跑 7 天」的金额，不要设成一个固定小数字。5 客户约 100 元/天，阈值就该在 700 元以上。

### 3.4 客户配额触顶

按该客户的 `quota_action` 配置：

- `alert` —— 仅告警，继续跑（可能超支，注意）
- `downgrade` —— 自动降到低频，观察是否影响交付
- `stop` —— 停止检测，**联系客户前先确认是配额设小了还是真的用超了**

```sql
SELECT stat_date, sum(total_amount)
FROM daily_cost_summary
WHERE workspace_id = :ws AND stat_date >= date_trunc('month', CURRENT_DATE)
GROUP BY 1 ORDER BY 1;
```

### 3.5 数据库不可用

```bash
docker compose -f /www/geo-data/docker-compose.yml ps
docker compose -f /www/geo-data/docker-compose.yml logs --tail=100 postgres
```

| 日志现象 | 原因 | 处置 |
|---|---|---|
| `could not resize shared memory` | `shm_size` 没生效 | 确认 compose 里 `shm_size: 1gb`，`docker compose up -d` 重建 |
| `No space left on device` | 磁盘满 | 先按 §3.7 清理，再启动 |
| `database system was not properly shut down` | 非正常关闭 | 通常自动恢复，等待日志出现 ready |
| `FATAL: sorry, too many clients` | 连接耗尽 | 见 §3.10 |
| 容器反复重启 | 数据目录权限 | `chown -R 999:999 /www/geo-data/pgdata` |

**重启**：

```bash
cd /www/geo-data && docker compose restart postgres
sleep 20 && docker compose ps      # 等 healthy
supervisorctl restart geo-api geo-worker   # 重建连接池
```

### 3.6 分区未创建（写入全部失败）⚠️

**症状**：日志大量 `no partition of relation "raw_answer" found for row`

**立即处置**：

```bash
docker exec -it geo-pg psql -U postgres -d geo -c "
SELECT create_monthly_partitions(CURRENT_DATE);
SELECT create_monthly_partitions((CURRENT_DATE + INTERVAL '1 month')::DATE);"
```

> ⚠️ `::DATE` 不能省：`DATE + INTERVAL` 得到的是 timestamp，不加会报 `function ... does not exist`。
> ⚠️ **只用这个函数建分区，不要手写 `CREATE TABLE ... PARTITION OF`**——函数里会收回 geo_app 对子分区的权限，手写会漏掉，等于开了绕过 RLS 的口子（见《数据库设计》§1）。

然后重跑失败任务（§3.1）。也可以在「备份与分区」页点「补建未来分区」（同一个函数，用迁移角色执行）；该页同时列出每张父表已建到哪个月，并检查子分区有没有漏收 geo_app 的权限。

**预防**：宝塔计划任务每月 25 日建下月分区，**该任务失败必须是 critical 告警**。建议一次建未来 3 个月，容错空间更大。

```bash
# 检查已有分区
docker exec -it geo-pg psql -U postgres -d geo -c "
SELECT tablename FROM pg_tables
WHERE tablename LIKE 'raw_answer_%' ORDER BY 1 DESC LIMIT 6;"
```

### 3.7 磁盘告警

```bash
df -h /
du -sh /www/wwwroot/geo/logs /www/backup /www/geo-data/pgdata
```

**按顺序清理**：

```bash
# ① 老备份（已上传 OSS 的）
find /www/backup -name "*.dump*" -mtime +7 -delete      # 含加密备份 .dump.age 与迁移前备份

# ② 日志
find /www/wwwroot/geo/logs -name "*.log.*" -mtime +7 -delete
docker exec geo-pg sh -c 'find /var/lib/postgresql/data/log -mtime +7 -delete'

# ③ Docker 无用镜像
docker image prune -a -f

# ④ 数据库膨胀
docker exec -it geo-pg psql -U postgres -d geo -c "VACUUM (ANALYZE);"
```

**仍不够**：归档最老的分区（§5.3），或扩容——甲骨文 Always Free 通常含 200GB 块存储配额，你现在只用 95.8GB。

> ⚠️ **本地不应存在截图文件**。若 `du` 发现有，说明转存逻辑写了临时文件没清理，是 bug，要修。

### 3.8 截图转存堆积

```sql
SELECT count(*) FROM raw_answer
WHERE run_date >= CURRENT_DATE - 7 AND screenshot_oss_key IS NULL;
```

`screenshot_oss_key` 为 `NULL` 才是待转存；`''` 表示供应商本条没给截图，不算堆积。

排查顺序：OSS 凭证是否过期 → 跨境上传是否超时 → OSS bucket 权限 → 转存任务是否在跑。修好后手动补传一次：

```bash
cd /www/wwwroot/geo && ./venv/bin/python -m app.cli sweep-screenshots
```

> ⏰ **`pageScreenshot` 只有 180 天有效期。** 堆积超过一周就要认真处理，否则是不可逆的证据丢失。

### 3.9 客户报告数据异常 / 提及率骤降

**先排除数据问题，再当业务问题。**

```sql
-- ① 该客户昨天到底跑了多少次
SELECT platform_code, count(*), count(mention_position) AS mentioned
FROM raw_answer
WHERE workspace_id = :ws AND run_date = CURRENT_DATE - 1
GROUP BY 1;

-- ② 和前一天比，检测次数是否一致
SELECT run_date, count(*) FROM raw_answer
WHERE workspace_id = :ws AND run_date >= CURRENT_DATE - 7
GROUP BY 1 ORDER BY 1;
```

| 判断 | 结论 |
|---|---|
| 检测次数明显变少 | **数据管道问题**，走 §3.1 |
| 次数正常但提及数掉了 | 可能是真实业务变化 → 进运营中心看归因 |
| 某个平台全部未提及 | 该平台可能改版或判定异常 → 人工抽查原文 |
| 所有客户同时下滑 | **大概率是判定逻辑或 Provider 侧变化**，不是业务 |

> 最后一条特别重要：**多个不相关客户同时异动，几乎一定是系统问题。**

### 3.10 数据库连接耗尽

```sql
SELECT usename, application_name, state, count(*)
FROM pg_stat_activity GROUP BY 1,2,3 ORDER BY 4 DESC;

-- 谁在事务里闲着（最常见的元凶：协程在等外部 API 时占着连接）
SELECT pid, usename, now() - xact_start AS xact_age, left(query, 80)
FROM pg_stat_activity
WHERE state = 'idle in transaction' ORDER BY xact_start;
```

```bash
# 应急：重启应用释放连接
supervisorctl restart geo-api geo-worker
```

**根治**：

1. 核对各进程连接池配置总和是否超出预算（《部署与运维方案》§3.1，合计 ≤ 55）
2. 上面第二条查询有大量 `idle in transaction` → 代码在调用外部 API 期间持有事务，按 §3.1 的写法改成「短事务读 → 释放 → 调 API → 短事务写」
3. 确认 `geo_app` 的兜底超时仍在：`SELECT rolconfig FROM pg_roles WHERE rolname = 'geo_app';` 应含 `idle_in_transaction_session_timeout=60s` 与 `plan_cache_mode=force_custom_plan`（`preflight` 的「应用角色设置」也查这两项）

### 3.11 ⚠️ 实例被回收 / 无法访问（Always Free 最坏情况）

**这是选择 Always Free 必须准备的场景。**

1. 确认是实例问题还是网络问题（从其他网络 ping、看甲骨文控制台）
2. 若实例已被回收：**创建新实例**（同区域，ARM64，Ubuntu 24.04）
3. 走 §5.4 迁移流程。**旧机已无法访问时，§5.4 的【旧机】步骤和 pgdata 拷贝都做不了**，数据只能从 OSS 上最新的加密备份逻辑恢复：按 §5.2 的 ①–④ 在新机正式容器里执行（需要**你自己的 OSS 账号**下载 + **离线保存的备份私钥**解密；**先建 `geo_app` 角色再 `pg_restore`**），其余按 §5.4 核对清单
4. **恢复时间预期：半天**（前提是备份和脚本齐全，且演练过）。逻辑恢复会丢失最后一次备份之后的数据，恢复后按 §3.3 的方式补跑这段时间的检测任务

> 这也是为什么每月的恢复演练不能省。**演练过的团队半天恢复，没演练过的可能永远恢复不了。**

### 3.12 心跳缺失（外部心跳服务告警）

告警来自外部服务，说明某个计划任务**超时没有报到**。

1. **先确认服务器是否在线**：从本机 ping / SSH，看甲骨文控制台。不在线 → §3.11
2. 在线 → 看心跳面板是哪个任务，查宝塔计划任务日志：
   - 任务根本没执行 → 计划任务被停用或宝塔面板异常，手动执行一次并恢复计划任务
   - 执行了但失败 → 按任务类型走对应章节（轮询 §3.1、备份 §5.1、分区 §3.6）
   - 执行成功但没 ping → 检查 `.env` 中心跳 URL、服务器出网是否正常
3. 只有轮询任务心跳缺失时，检测结果会停止入库，优先处理

### 3.13 owner 无法登录（MFA 设备丢失）

owner 强制 MFA，而 owner 只有你一个——手机丢了就进不了系统。按顺序：

1. **用恢复码登录**：开启 MFA 时生成的 10 个一次性恢复码（应存在密码管理器里）。登录后**立即重新绑定 MFA 并重新生成恢复码**（旧码作废）
2. **恢复码也没有了**：SSH 上服务器执行

   ```bash
   cd /www/wwwroot/geo && ./venv/bin/python -m app.cli reset-mfa --email <你的邮箱>
   ```

   该命令清除 MFA 绑定和全部恢复码、吊销该用户所有会话，并写审计日志（`mfa_reset`）。下次登录强制重新绑定
3. **SSH 也进不去** → 走 §3.11

> SSH 密钥、恢复码、备份私钥要分开存放：任意一样丢了，另外两样还能把你带回来。


### 3.14 大模型调用失败（归因生成失败 / 本地模型补算失败）

症状：运营中心问题展开页显示「归因生成失败：……」，或收到「本地模型补算失败 n 条」告警。**规则摘要与规则建议不依赖大模型，照常可用**，不影响客户看板。

```bash
cd /www/wwwroot/geo
./venv/bin/python -m app.cli llm-smoke          # 每个路由的主模型各调一次：看是密钥、网络、路由还是单价的问题
```

| 现象 | 原因 | 处置 |
|---|---|---|
| `not_configured`：没有模型路由 / prompt | 新库没导入 prompt，或路由被删 | `python -m app.cli sync-prompts`（幂等）；路由在「Prompt 与模型」页查看与修改 |
| `not_configured`：未配置密钥 | `.env` 没有 `ANTHROPIC_API_KEY` / `LLM_OPENAI_COMPAT` | 补上（文件权限 600）后 `supervisorctl restart geo-api geo-worker` |
| 401 / 403 | 密钥失效或额度用完 | 换密钥、充值，再冒烟 |
| 超时 / 5xx 反复出现 | 模型侧过载或跨境线路波动 | 网关已自动重试并切备用模型；持续失败等恢复后补跑（见下） |
| `failed`：两次都不符合格式 | 模型输出跑偏（换了模型或改了 prompt 之后常见） | 看 `llm_call_log` 的 `error`；在「Prompt 与模型」页对旧版点「只用这一版」回滚，或把路由改回原模型（改动都在审计日志里，可查是谁、何时改的） |

**补跑**：恢复后执行一次兜底，补齐没补算的判定、重试失败的归因（已成功的不会再调用、不会重复花钱）：

```bash
./venv/bin/python -m app.cli generate-attributions --date <YYYY-MM-DD>   # 不带 --date 默认昨天
```

单个问题也可以在运营中心展开页点「重新生成」（失败时保留原来成功的结果）。补算没完成的问题当天不出归因，这是有意的：用没补算的判定去归因，结论是错的。

### 3.15 告警推送不到 / 告警链路实测（M5）

症状：「告警规则」页的告警记录显示「未送达」，或者明明该有告警，群里却没收到。**企业微信、飞书出错时 HTTP 照样返回 200，错误码在返回体里**，所以先看错误码，不要看状态码。

```bash
cd /www/wwwroot/geo
./venv/bin/python -m app.cli alert-test                  # 每个已配置的渠道发一条测试消息，打印 ok 或错误码
./venv/bin/python -m app.cli alert-test --channel feishu # 只测一个渠道
```

| 现象 | 原因 | 处置 |
|---|---|---|
| 企业微信 `errcode=93000` | webhook 地址无效（机器人被删或地址抄错） | 群里重新添加机器人，把新地址写进 `.env` 的 `ALERT_WECOM_WEBHOOK`，重启后再测 |
| 飞书 `code=19021` | 机器人开了签名校验，但 `.env` 没配或配错 `ALERT_FEISHU_SECRET`，或服务器时间偏差超过 1 小时 | 配好密钥；`timedatectl` 看时间同步 |
| 飞书 `code=19024` 等关键词类错误 | 机器人设了「自定义关键词」，消息里没有 | 关键词加上「GEO」（每条告警都以【GEO 级别】开头） |
| 邮件 `SMTPAuthenticationError` | 用户名 / 密码错，或邮箱要求用「授权码」而不是登录密码 | 在邮箱后台生成授权码填进 `SMTP_PASSWORD` |
| 邮件超时 | 云厂商封了 25 端口；465 / 587 被安全列表拦 | 用 465（`SMTP_TLS=ssl`）或 587（`starttls`），甲骨文安全列表放行出站 |
| 记录里有 `fallback` | 规则里的渠道一个都没配置，告警改推了已配置的渠道 | 到「告警规则」把规则的渠道改成实际在用的 |
| high / critical 告警「未送达」 | 推送时渠道暂时不可用 | `retry-alerts` 每 10 分钟重推一次，最多 3 次；三次都失败的要人工看 |

**告警链路实测清单**（上线前做一次；换了机器人、改了 `.env` 之后再做一次）：

- [ ] `alert-test` 每个渠道都是 `ok`，群里 / 邮箱里都收到了测试消息
- [ ] 「告警规则」页每条规则的渠道都是已配置的（页面上方的推送渠道卡片显示哪些已配置）
- [ ] 余额：在「数据源与单价」看余额与可用天数；可用天数低于阈值时群里收到「检测 API 余额只够跑约 N 天」
- [ ] 外部心跳：在宝塔里停掉 `poll` 计划任务，15 分钟内心跳服务发出告警；恢复计划任务后心跳服务恢复正常
- [ ] `retry-alerts` 计划任务已加，心跳地址 `HEARTBEAT_URL_RETRY_ALERTS` 已配

> ⚠️ **M5 之前的版本会把 webhook 完整地址写进日志**（httpx 库自己的请求日志，企业微信的密钥就在地址的 `?key=` 里）。如果服务器上已经配过 webhook 并跑过任务：在群里删掉旧机器人、新建一个，把新地址换进 `.env`；清理 `app.log`、`worker.log` 与宝塔计划任务日志里的旧记录。M5 起这类日志已压住（有测试）。

### 3.16 客户收不到报告推送 / 导出超限 / 查审计日志（M5）

**客户收不到报告推送**。客户的群机器人与收件邮箱在「交付与白标」页按客户配置（加密存，页面只显示「已配置」）。报告发布后自动推一次；推送在后台跑，结果显示在报告编辑页的「推送给客户」卡片里，**看错误码**（与 §3.15 相同：HTTP 200 也可能失败）。

| 现象 | 原因 | 处置 |
|---|---|---|
| 卡片显示「客户没有配置推送渠道」 | 这个客户没配群机器人、也没配邮箱 | 「交付与白标」→ 该客户「设置」，填好后「发测试消息」（会发到客户群里，先跟客户打招呼） |
| 企业微信 `93000` / 飞书 `19021` 等 | 地址失效、签名密钥不对 | 让客户在群里重建机器人，把新地址填进去（旧的直接覆盖）；飞书开了签名的同时填签名密钥 |
| 保存时提示「机器人地址应以 … 开头」 | 只收企业微信、飞书官方域名的 https 地址（服务端要往这个地址发请求，任意地址等于开了出网口子） | 复制群机器人设置里的完整地址 |
| 邮件失败「未配置邮件」 | 服务器没配 SMTP | 按《部署与运维方案》上线清单「告警与报告推送」配好 `SMTP_*`。**`SMTP_FROM` 的显示名会出现在客户的收件箱里**，写成交付品牌或中性名称（如 `星河咨询 <report@example.com>`），不要写系统名 |
| 推送失败了 | 不会自动重推 | 修好渠道后在报告编辑页点「重新推送」（只给 owner；同一份报告可以重复推，每次都记审计） |

推送内容只有交付品牌、标题、周期、「本期结论」前几条和客户视图的登录链接（`PUBLIC_BASE_URL` + `/c/login`，要登录才能看），不带附件、不发免登录链接。

**定时起草没有出现**：`schedule-reports` 每天跑一次，只处理报告周期不是「不自动起草」、状态为试用 / 正式的客户；最近一个完整周期（每周 = 上周一至周日，每月 = 上个月）在该品牌下还没有报告、且期内有回答才起草。已经有报告（手动起草的也算，失败的不算）就跳过，所以重复跑不会多起草；漏跑一天，第二天会补上。起草完会给我们自己的告警渠道发一条「复盘报告待审阅」（low 级）。只起草、不发布、不推送。

**导出超限**（客户或运营反馈「今天的导出次数已用完」）：每个账号每个业务日（北京时间零点重置）能导出报告 PPTX、文章 Word、审计日志的次数有上限，默认运营 / 审核员 50 次、客户 20 次，owner 不限。确有需要时 owner 在「用户与权限」页底部调高；在线查看、复制文本、图表 PNG 不算导出。

**查审计日志**：「系统管理 → 审计日志」按操作、账号邮箱、客户、时间筛选；「导出 CSV」最多 1 万行（UTF-8 带 BOM，Excel 直接打开），导出本身也记一次审计。审计日志只能追加，数据库层面就改不了（A-11）。

### 3.17 客户数据导出（M6）

**什么时候用**：客户提出要自己的数据（合规请求）、服务终止后交接、删除客户数据之前（删除要求先下载过一份导出包）。入口：「客户与套餐」→ 该客户「数据导出」。

**包里有什么**：客户自己提供的资料（品牌、别名、产品、竞品、自有账号、品牌口径、知识库正文、问题清单）和客户视图里本来就能看到的数据（监测结果、信源、品牌排名、已发布的内容与报告），可选附截图。成本、配额、监测配置、对照组、检索词、推理过程、未发布的稿件与报告、内部人员一律不在包里。包里的 `README.txt` 是给客户看的说明，`manifest.json` 有每个文件的 SHA-256；页面上的 SHA-256 是整个 ZIP 的，发给客户时可以一起给，对方能核对文件完整。

| 现象 | 原因 | 处置 |
|---|---|---|
| 一直「排队中」 | Worker 没起来或队列堵了 | `supervisorctl status geo-worker`；30 分钟没开始的会被 `sweep-jobs` 标成失败，修好 Worker 后重新发起 |
| 「失败：打包任务中断」 | Worker 中途重启或被杀 | 重新发起即可（同一客户同时只能有一份在打包，失败的不占位） |
| 「失败：打包出错：OSError」之类 | 临时目录写满（含截图的包可能上 GB）、对象存储写失败 | `df -h /tmp`；清理后重新发起，或先导不含截图的版本。对象存储的问题看 Worker 日志里的 `external_call` |
| 下载提示「已过期」 | 导出包只保留 7 天，`purge-exports` 每天删过期文件 | 重新发起一份 |
| 浏览器下载很慢或卡住 | 含截图的大包整个经 API 流式下载，浏览器先攒在内存里再保存 | 先导不含截图的版本；确实要截图的，在内存足够的电脑上下载 |

发起与每次下载都记审计（`export`，kind 分别是 `workspace_data`、`workspace_data_download`），在审计日志里按客户能查到谁什么时候导出、下载了几次。

**删除客户数据**（不可逆，只给 owner）：「客户数据」页底部。只有已终止的客户能删；要先下载过一份导出包，或勾选「不导出，直接删除」；输入客户名确认后再弹一次确认。

- 删什么：该客户的全部业务数据（监测结果、截图、知识库、问题与词库、文章与发布、报告、告警与后台任务记录、成本明细、账号角色与邀请……）与对象存储里按客户存的全部文件（截图、报告、文章配图、交付 logo、导出包、分区归档）。绑定这个客户的客户账号匿名化并停用
- 留什么：审计日志、成本日汇总（成本中心的历史月份照常可查）、客户记录本身（名称、套餐、服务期、服务费；联系人与备注清空）。客户状态变为「已归档」，「客户与套餐」勾选「显示已归档」能看到
- **备份**：加密备份锁定 30 天、31 天后由备份桶的规则删除，已删除的数据最长还会在备份里留 31 天。恢复演练用的是整库备份，演练完照常删掉临时容器，**不要把已删除客户的数据从备份里恢复回生产**；客户问起时如实告知「备份最长 31 天后自然消失」
- 删除在后台跑，结束前做**零残留扫描**：逐表按客户计数、逐个存储前缀列举，任一项不为零任务就失败、页面列出残留（如「表 xxx：3 行」「文件 reports/12/：1 个」），客户仍是已终止。常见原因：删除过程中有检测结果或截图恰好写进来、对象存储删除失败。处理：确认没有还在跑的任务后**重新发起删除**（删除是幂等的，会把剩下的删干净）；对象存储反复删不掉，看 Worker 日志里的 `external_call` 与 RAM 权限（要有 `DeleteObject`）
- 删除后该客户的管理端页面一律打不开（404），客户记录不能再改、不能再导出

**数据保留期**：客户改为「已终止」的那一刻开始算，截止日 = 终止日（北京时间）+ 保留天数（默认 90，「客户数据」页可改，改了截止日跟着变）。截止前 14 / 7 / 1 天各提醒一次（low），截止当天起每天提醒（medium），**系统不会自动删除**——删除不可逆，由你确认后手动做。「客户与套餐」页勾选「只看 30 天内到期」能同时筛出服务期与数据保留期快到或已过的客户。

---

## 4. 变更流程

### 4.1 部署新版本

M7 起用部署脚本，不再手敲命令（首次部署见 §7）：

```bash
cd /www/wwwroot/geo
bash deploy/deploy.sh --dry-run    # 先看：将部署哪些提交、有没有新迁移、依赖变没变；不改任何东西
bash deploy/deploy.sh              # 部署；全程输出同时追加到 logs/deploy.log
```

脚本按顺序做（原来的「部署前必做三件事」都在里面）：

1. **检查**：同一时间只能一个部署；工作区干净（服务器上不改代码）；**没有排队或运行中的后台任务**（导出、删除、报告等；有就停下，等它们跑完，或加 `--allow-running`——Worker 重启后它们会重跑）；拿到全部计划任务的锁（正在跑的等它跑完，最多 10 分钟）——**部署期间计划任务的那一次直接跳过**，不会出现「新代码、旧表结构」
2. **备份**：删掉上一次部署留下的明文备份，`pg_dump` 一份新的到 `/www/backup/pre_deploy_<时间>_<提交>.dump`（权限 600；任何时候最多一份明文，每日加密备份不受影响）
3. **拉代码、装依赖**：`git pull --ff-only`；`pip install -r requirements-dev.txt`（越权测试要 pytest；版本全部由 `constraints.txt` 锁定，§4.4）
4. **越权测试**：用 `geo-pg` 的同一个镜像起一个临时容器（随机密码、只绑本机端口 55433、跑完删除），在里面建测试库、迁移到最新、跑权限自检与越权测试——**不碰生产库**，同时等于把新迁移先演练了一遍（坏掉的迁移通常在这一步就被拦住）
5. **前端构建**到 `web/dist.new`，客户入口包扫描（不能出现系统名与管理端接口路径）
6. **迁移**（整批一个事务）
7. **上线**：导入 prompt 基线；用新前端替换 `web/dist`（旧版本的静态文件拷进新目录，开着页面的人懒加载不报错）；`supervisorctl restart geo-api geo-worker`；健康检查；等 Worker 应答；`preflight`

**失败了怎么办**：

- **第 1 – 6 步失败**（含迁移本身）：脚本自动把代码退回原提交、按原来的锁定重装依赖、删掉 `web/dist.new`，**不重启**——旧版本照常服务，什么都不用做。看输出里的报错修好再部署
- **第 7 步失败**：迁移已执行，脚本不自动回退（旧代码不一定能跑新表结构），停下并打印回退步骤：`alembic downgrade` 到部署前的版本、`git reset --hard` 到原提交、重装依赖、重建前端、重启；或用 `pre_deploy_*.dump` 恢复（§4.2）。只是 `preflight` 有失败项时新版本已经上线，按它的说明处理

> 脚本里的重启命令、健康检查地址、容器名、备份目录都能用环境变量改（见脚本开头），换了进程管理方式时不用改脚本。

### 4.2 数据库迁移

部署脚本已经包含备份与迁移（§4.1）。下面是手动迁移或回退时用的命令：

```bash
# 备份（部署脚本留下的 /www/backup/pre_deploy_*.dump 就是这一份）
# 本地明文备份，只为迁移失败时能立即回滚（加密备份需要离线私钥）；迁移验证通过后删除
docker exec geo-pg pg_dump -U postgres -Fc geo > /www/backup/pre_migrate_$(date +%F_%H%M).dump
# 预览 SQL
./venv/bin/alembic upgrade head --sql > /tmp/migration.sql && less /tmp/migration.sql
# 执行
./venv/bin/alembic upgrade head
# 回滚（如需）
./venv/bin/alembic downgrade -1
```

> ⚠️ **分区表的 `PARTITION BY` 不能后加。** 涉及分区结构的变更只能重建表 + 迁数据，属于停机操作，务必先在测试库演练。

### 4.3 修改配置

- **应用配置**（`.env`）→ 改完 `supervisorctl restart geo-api geo-worker`
- **数据库参数**（compose 的 `command`）→ `docker compose up -d` 重建容器（数据在卷里，不丢）
- **业务配置**（告警阈值、单价、路由）→ **走管理端界面，不要直接改库**

### 4.4 升级依赖（在开发环境做，不在服务器上做）

全部 Python 依赖（含间接依赖）的版本锁在 `constraints.txt`，`requirements.txt` 开头的 `-c constraints.txt` 让任何 `pip install -r requirements.txt` 都按它装——服务器上照旧执行 §4.1 的命令即可，装到的与 CI 测过的完全一样。**不要在服务器上 `pip install --upgrade`**，也不要手改 `constraints.txt`。

升级一个直接依赖（如 fastapi）：

```bash
# ① 新版本发布满两周，且 PyPI 上有 aarch64 的预编译 wheel（manylinux，glibc ≤ 2.28）或纯 Python 包
# ② 改 requirements.txt 里的版本；在 constraints.txt 里删掉它与只被它依赖的包（如 fastapi 与 starlette）那几行
.venv/bin/pip install -r requirements-dev.txt          # 删掉的那几行按新版本重新解析，其余照旧锁定
.venv/bin/python scripts/check_constraints.py --update # 按当前虚拟环境重新生成 constraints.txt
.venv/bin/python scripts/check_constraints.py --wheels # 一致性 + aarch64 wheel
# ③ 全部测试与浏览器验收脚本重跑通过后，requirements.txt 与 constraints.txt 一起提交
```

整体升级（例如半年一次）：清空 `constraints.txt` 里除文件头以外的内容，新建虚拟环境 `pip install -r requirements-dev.txt`，再 `--update`、`--wheels`、全部验收。新增依赖同理：先确认满两周、有 aarch64 wheel，加进 `requirements.txt` 后重装、`--update`。

> 服务器的 glibc 版本（`ldd --version`）若高于 2.28，`--wheels` 可加 `--glibc 2.xx` 放宽；低于 2.28 时按实际版本收紧后重查一遍，有不满足的包要换版本。前端依赖由 `web/package-lock.json` 锁定，部署用 `npm ci`，不另做。

---

## 5. 备份与恢复

### 5.1 手动备份

```bash
# 与计划任务同一个脚本：加密 + 上传（见《部署与运维方案》§11）
bash /www/wwwroot/geo/scripts/backup.sh
ls -lh /www/backup/ | tail -5
```

> 服务器上的备份子账号只能写、不能读不能删（《部署与运维方案》§11.1），所以**在服务器上看不到、也删不掉 OSS 里的备份**——这是设计如此，不是故障。

### 5.2 恢复演练（每月一次，不要跳过）

**在临时容器里恢复，不碰生产库。** 备份是加密的，服务器上的子账号也没有读权限，所以演练同时验证了三件事：OSS 里真的有备份、私钥真的能解、恢复流程真的能跑通。

```bash
# ⓪ 取备份：用你自己的 OSS 账号下载最近一份 geo_YYYY-MM-DD.dump.age 到演练机器
#    把离线保存的私钥临时放到 /tmp/backup-key.txt（演练结束立即删除）

# ① 起一个临时库
docker run -d --name geo-pg-test -e POSTGRES_PASSWORD=test \
  -p 127.0.0.1:5433:5432 --shm-size=1g pgvector/pgvector:pg16
sleep 20

# ② 恢复
#    pg_dump 不含角色（角色是集群级对象），必须先建 geo_app，
#    否则 pg_restore 里所有 GRANT ... TO geo_app 都会失败，恢复出的库应用连不上 / 全部 permission denied
docker exec -i geo-pg-test psql -U postgres -c "CREATE ROLE geo_app LOGIN PASSWORD '<与 .env 中一致>';"
docker exec -i geo-pg-test psql -U postgres -c "ALTER ROLE geo_app SET idle_in_transaction_session_timeout = '60s';"
#    迁移 017 的角色设置 pg_dump 同样不带：漏了它，接口第 6 次起会换成通用计划、慢一个数量级（《数据库设计》§4 ⑭）
docker exec -i geo-pg-test psql -U postgres -c "ALTER ROLE geo_app SET plan_cache_mode = 'force_custom_plan';"
docker exec -i geo-pg-test psql -U postgres -c "CREATE DATABASE geo;"
age -d -i /tmp/backup-key.txt geo_YYYY-MM-DD.dump.age \
  | docker exec -i geo-pg-test pg_restore -U postgres -d geo

# ③ 验证（行数 + 权限自检，自检 SQL 见《数据库设计》§5.1，期望全部 0 行 / f）
docker exec -it geo-pg-test psql -U postgres -d geo -c "
SELECT count(*) FROM raw_answer;
SELECT count(*) FROM workspace;
SELECT max(run_date) FROM raw_answer;"
docker exec -i geo-pg-test psql -U postgres -d geo < /www/wwwroot/geo/scripts/check_privileges.sql

# ④ 清理（私钥一并删除）
docker rm -f geo-pg-test
shred -u /tmp/backup-key.txt geo_YYYY-MM-DD.dump.age
```

**在管理端记录本次演练结果**（系统管理 →「备份与分区」→ 登记一次演练：结果、用的哪份备份、行数核对与权限自检是否通过、过程与问题）。超过 35 天没有成功演练，页面标黄。

### 5.3 归档旧分区（M6）

**先导出，后删除，顺序不能反。** 导出、校验、登记由每月的计划任务 `archive-partitions` 做；删除仍由你用迁移角色手工执行。

1. 计划任务每月跑一次（也可以手动跑，先 `--dry-run` 看要归档哪些月份、多少行）：

   ```bash
   cd /www/wwwroot/geo && ./venv/bin/python -m app.cli archive-partitions --dry-run
   cd /www/wwwroot/geo && ./venv/bin/python -m app.cli archive-partitions
   ```

   它把 12 个月以前的分区（`raw_answer`、`answer_reference`、`answer_brand_ranking`、`answer_keyword_eval`、`answer_video`、`cost_record`、`llm_call_log`）按客户导出成 `archive/ws-{客户}/{表}/{YYYYMM}.jsonl.gz`（没有客户的行放 `archive/global/…`），从对象存储读回校验字节与行数、再数一遍库里的行数，三者对上才在「备份与分区」页登记；输出的最后是这个月的删除 SQL，同时给告警渠道发一条「旧分区已归档」。审计日志的分区不归档、不删
2. 到「系统管理 → 备份与分区 → 分区 → 明细」确认要删的分区都标着「已归档 N 行」。旁边的「行数（估计）」来自统计信息，没分析过的分区显示 0，以「已归档 N 行」为准（命令登记前已经按库里的实际行数核对过）
3. 用迁移角色执行命令打印出的 SQL（七张表在一个事务里 `DETACH PARTITION` + `DROP TABLE`）。geo_app 没有这个权限，也不应该有：

   ```bash
   docker exec -i geo-pg psql -U postgres -d geo   # 粘贴 archive-partitions 打印的 BEGIN; … COMMIT;
   ```

4. 重跑一次 `archive-partitions --dry-run`，刚删的月份不再出现

**从归档恢复一个月**（客户要查一年前的明细、或误删）：

```bash
# ① 迁移角色重建分区
docker exec -i geo-pg psql -U postgres -d geo -c "SELECT create_monthly_partitions('2025-09-01');"
# ② 从对象存储下载这个月这张表的全部归档文件（各客户的 archive/ws-*/raw_answer/202509.jsonl.gz 与 archive/global/…）
# ③ 导入：每行一个 JSON，用 CSV 模式加两个不会出现的控制字符做引号与分隔符，JSON 原样进来
docker exec -i geo-pg psql -U postgres -d geo <<'SQL'
CREATE TEMP TABLE restore_rows (doc jsonb);
\copy restore_rows (doc) FROM PROGRAM 'zcat /tmp/restore/*.jsonl.gz' WITH (FORMAT csv, QUOTE e'\x01', DELIMITER e'\x02')
INSERT INTO raw_answer OVERRIDING SYSTEM VALUE SELECT (jsonb_populate_record(NULL::raw_answer, doc)).* FROM restore_rows;
SQL
```

`id` 是 `GENERATED ALWAYS`，必须带 `OVERRIDING SYSTEM VALUE` 才能放回原来的 id。最后那句 `INSERT` 与代码里的 `RESTORE_INSERT` 是同一句，测试每次都按它从归档恢复一遍并逐行比对。**已删除数据的客户，归档文件随删除一起删掉了，不要也恢复不了**。

### 5.4 迁移到新服务器

```bash
# 【旧机】停应用（保留数据库以做最终备份）
supervisorctl stop geo-api geo-worker
docker exec geo-pg pg_dump -U postgres -Fc geo > /www/backup/final.dump
docker compose -f /www/geo-data/docker-compose.yml down
tar czf /tmp/pgdata.tar.gz -C /www/geo-data pgdata
tar czf /tmp/app.tar.gz -C /www/wwwroot geo

# 【新机】装 Docker（见部署方案 §4.1）、装宝塔、改时区
timedatectl set-timezone Asia/Shanghai
mkdir -p /www/geo-data /www/wwwroot
tar xzf pgdata.tar.gz -C /www/geo-data
tar xzf app.tar.gz -C /www/wwwroot

# 用【完全相同的镜像 tag】启动
cd /www/geo-data && docker compose up -d
```

**迁移后核对清单**：

- [ ] 镜像 tag 与旧机一致（**版本不同起不来**）
- [ ] 架构一致（ARM ↔ x86 不能直接拷 pgdata）
- [ ] `docker exec geo-pg psql -c "SHOW timezone;"` 为 Asia/Shanghai
- [ ] `vector` 扩展存在
- [ ] 数据行数与迁移前一致
- [ ] Nginx 反代与 SSL 已配
- [ ] 宝塔计划任务全部重建（按 `python -m app.cli crontab --baota` 的输出，§7.10）
- [ ] Supervisor 进程已配置
- [ ] **回调地址已在模力指数后台更新**（换 IP/域名了）
- [ ] 防火墙：云安全列表 + iptables 两层都放行
- [ ] 跑一次越权测试

> ⚠️ **物理迁移要求主版本号和 CPU 架构都一致。** 跨版本或跨架构必须走 `pg_dump` / `pg_restore` 逻辑迁移。

---

## 6. 上线前检查清单

每次重大发布前逐条确认：

- [ ] 数据库已备份
- [ ] **越权测试通过**（部署脚本第 4 步自动跑，失败即停）
- [ ] 迁移已在测试库演练（部署脚本第 4 步在临时容器里迁移到最新，即是演练；涉及大表的迁移另在恢复演练的库上试一遍耗时）
- [ ] 下月分区已存在
- [ ] **`python -m app.cli preflight` 没有 ✗**（配置、计划任务心跳、数据库、Redis 与 Worker、对象存储、服务器逐项自检，不打印密钥；M7）
- [ ] 宝塔计划任务与 `python -m app.cli crontab --baota` 的输出一致，外部心跳服务里每个任务都有检查（周期、宽限见输出）
- [ ] 磁盘余量 > 30%
- [ ] API 余额充足
- [ ] 告警规则启用且接收人正确（「系统管理 → 告警规则」：停用的规则不推送）
- [ ] 改过大模型密钥或路由时 `llm-smoke` 全部成功
- [ ] 改过告警渠道时 `alert-test` 全部 `ok`（§3.15）
- [ ] 改过对象存储凭证或权限时：在「客户数据」页给测试客户导出一次并下载（分片上传、流式读取），再跑一次 `purge-exports`（删除）（M6）
- [ ] 回滚方案明确（回滚到哪个版本、迁移能否 downgrade）

---

## 7. 首次部署（宝塔面板，从零到上线，M7）

> 服务器上 M0 – M6 的操作此前一项都没做。这一章把它们按「从零开始」的顺序排好，迁移、装依赖都只做一次；《总索引》里原来各里程碑的上线清单是给「已经上线、逐版升级」的服务器用的，首次部署不看它们。以后升级只看 §4.1。
>
> **每一步标了在哪做**：
>
> - **【面板】** 在宝塔面板里点。宝塔各版本的菜单名称略有出入（下面按 9.x 写），找不到时在「软件商店」里搜关键字
> - **【命令】** 在宝塔左侧「终端」里执行，或用你自己的 SSH 登录后先 `sudo -i` 切到 root 再执行。**全部命令都以 root 执行**，宝塔的计划任务也以 root 运行，两边一致
> - **【控制台】** 在甲骨文、阿里云、GitHub、心跳服务等的网页上操作
>
> 面板能做的都放在面板；面板的做法与部署脚本、自检的假设冲突的几处用命令，并写明了原因（PostgreSQL 容器、Python 虚拟环境、Supervisor）。
>
> 每一步后面有「验证」，做完再往下。**所有密钥只写进服务器上的 `.env`（权限 600）与各服务自己的配置文件**，不要贴进聊天、工单或文档。

### 7.0 开始前准备

**① 代码合进 main**【控制台】：GitHub 上把要部署的 PR 合并到 `main`。服务器克隆的是默认分支，部署脚本也只拉它的上游分支，没合并就拉不到。

**② 域名**【控制台】：在域名服务商的 DNS 里加一条 A 记录，指向服务器公网 IP（甲骨文控制台 → 计算 → 实例 → 实例详细信息里的「公共 IP 地址」）。境外服务器，见《部署与运维方案》§6.3。

验证：自己电脑上 `ping 你的域名`，显示的是服务器 IP。

**③ 阿里云 OSS：两个 bucket、两个子账号**【控制台】

1. OSS 控制台 → Bucket 列表 → 创建 Bucket，建两个，读写权限都选「私有」，地域选同一个国内区域：截图 bucket（截图、报告 PPTX、知识库文件、客户数据导出包）、备份 bucket（每日加密备份）。记下 Endpoint（如 `oss-cn-hangzhou.aliyuncs.com`）
2. 备份 bucket → 数据安全 → 合规保留策略：保留 30 天，创建后点「锁定」（未锁定的策略不生效；锁定后保留期内谁都删不掉，包括主账号）。数据管理 → 生命周期：新建规则，作用于整个 bucket，文件最后修改时间超过 31 天删除（《部署与运维方案》§11.1）
3. RAM 访问控制 → 用户 → 创建用户：`geo-app`、`geo-backup` 两个，访问方式只勾「OpenAPI 调用访问」。AccessKey 只在创建时显示一次，存进密码管理器
4. RAM 访问控制 → 权限策略 → 创建权限策略 → 脚本编辑，按下面各建一条（把 `<截图bucket>`、`<备份bucket>` 换成实际名称），再到「用户 → 添加权限」分别授给对应的用户

`geo-app`（应用用：截图 bucket 的读、写、列举、删除）：

```json
{
  "Version": "1",
  "Statement": [
    {"Effect": "Allow", "Action": ["oss:ListObjects"], "Resource": ["acs:oss:*:*:<截图bucket>"]},
    {"Effect": "Allow",
     "Action": ["oss:PutObject", "oss:GetObject", "oss:DeleteObject", "oss:AbortMultipartUpload"],
     "Resource": ["acs:oss:*:*:<截图bucket>/*"]}
  ]
}
```

`geo-backup`（备份用：**只能写**，读不了、删不掉）：

```json
{
  "Version": "1",
  "Statement": [
    {"Effect": "Allow", "Action": ["oss:PutObject"], "Resource": ["acs:oss:*:*:<备份bucket>/*"]}
  ]
}
```

§7.9 第一次上传时若报缺某个只读权限，按报错只补那一项，不要给整桶读写。

**④ age 密钥对（备份加密）**【你自己的电脑】：装 age（macOS：`brew install age`；Windows：从 GitHub 的 `FiloSottile/age` Releases 下载），然后：

```bash
age-keygen -o geo-backup.key     # 屏幕上的 Public key: age1… 是公钥，§7.5 写进 .env
```

`geo-backup.key` 文件是私钥：存两份（密码管理器 + 离线介质），**永远不上服务器**。私钥丢了，所有备份作废。

**⑤ 外部心跳**【控制台】：注册一个外部心跳服务（如 Healthchecks.io），在它的通知设置里接上企业微信机器人或邮箱——服务器宕机、计划任务没跑时由它告警。检查项在 §7.10 逐个建。

**⑥ 告警渠道与邮件**【控制台】：

- 企业微信：群聊 → 添加群机器人 → 复制 webhook 地址；或飞书：群设置 → 群机器人 → 自定义机器人，开了「签名校验」的同时记下密钥
- 邮件：SMTP 地址、端口（465 或 587）、账号、授权码。**发件人显示名会出现在客户的收件箱里**：写交付品牌，不写系统名

**⑦ 大模型**【控制台】：Anthropic 控制台创建 API Key，并在组织设置里确认**联网搜索已开通**（方向分析用）；或准备国内模型的 OpenAI 兼容地址与 Key。可选：embedding 服务（如百炼，知识库向量检索）、Sentry DSN（错误聚合）——不配也能跑，`preflight` 会提醒。

### 7.1 服务器基础

**① 面板加固**【面板】「面板设置」：面板端口改成非默认值、「安全入口」保持开启、「授权 IP」填你常用的出口 IP、开启「面板 SSL」。**改端口前先在下面两层防火墙放行新端口**，否则改完就进不了面板。

**② 两层防火墙**：甲骨文有云上的安全列表与实例里的 iptables 两层，**两层都要放行**，只开一层就是「端口开了却连不上」。

- 【控制台】甲骨文 → 网络 → 虚拟云网络 → 实例所在子网 → 安全列表 → 添加入站规则：源 CIDR `0.0.0.0/0`、协议 TCP、目标端口 `80,443`（SSH 与面板端口在装宝塔时已经放行过）
- 【命令】实例里的 iptables（甲骨文的 Ubuntu 镜像自带一条拒绝其余流量的规则，放行要插在它前面）：

```bash
iptables -L INPUT -n --line-numbers                 # 找到 REJECT … icmp-host-prohibited 那一行，记下行号 N
iptables -I INPUT N -p tcp -m state --state NEW -m multiport --dports 80,443 -j ACCEPT
netfilter-persistent save                           # 重启后仍生效
```

没有那条 REJECT 就跳过这一步。

- 【面板】「安全 → 系统防火墙」：防火墙开着时确认 80、443 已放行（宝塔一般默认放行）

**③ SSH**【面板】「安全 → SSH 管理」：确认「密码登录」是关的、只用密钥登录（甲骨文默认如此）。要改 SSH 端口：先在两层防火墙放行新端口 → 改端口 → **新开一个窗口用新端口登录成功**，再关旧窗口、删掉 22 的放行规则。顺序反了会把自己锁在外面。

**④ 时区**【命令】（面板里没有改时区的地方；计划任务按它触发）：

```bash
timedatectl | grep "Time zone"                 # 应是 Asia/Shanghai
timedatectl set-timezone Asia/Shanghai         # 不是就改
```

**⑤ 在宝塔里装的软件**【面板】「软件商店」：

| 软件 | 怎么装 | 用途 |
|---|---|---|
| Nginx | 最新稳定版；ARM 上没有「极速安装」时选「编译安装」（要十几分钟） | 托管前端、反代 API |
| Redis | 7.x | Celery 队列与缓存（§7.4 改配置） |
| Docker | 左侧「Docker」，按提示安装（旧版本在软件商店里，叫「Docker 管理器」） | 只用来跑 PostgreSQL |
| Node.js | 「Node.js 版本管理器」里装 v22，并设为「命令行版本」 | 构建前端；部署脚本每次部署都要用 `npm` |

**这些不要装**（装了的在「软件商店 → 已安装」里卸载）：

- MySQL、PHP、phpMyAdmin、Pure-Ftpd：第一次登录宝塔时推荐的 LNMP 套件不要点，用不到的组件就是多出来的攻击面
- 宝塔的 PostgreSQL：会占 5432 端口，与 Docker 里的数据库冲突
- 「进程守护管理器 / Supervisor 管理器」「Python 项目管理器」：原因见 §7.8

**⑥ 命令行装的软件**【命令】：

```bash
apt update
apt install -y python3.12-venv supervisor age git curl unzip   # Ubuntu 24.04 自带 Python 3.12，补上 venv 模块
```

ossutil（备份上传用）：在阿里云官网的「ossutil 下载」页面复制 **Linux ARM64** 版本的下载链接，然后：

```bash
cd /tmp && curl -fLo ossutil.zip '<复制的下载链接>' && unzip -o ossutil.zip
find /tmp -maxdepth 3 -type f -name 'ossutil*' ! -name '*.zip'        # 看解压出来的可执行文件在哪
install -m 755 <上一行列出的文件> /usr/local/bin/ossutil                  # 文件名可能是 ossutil 或 ossutil64，统一装成 ossutil
```

**验证**【命令】：

```bash
uname -m                                       # aarch64
docker --version && docker compose version     # compose 没有输出时按《部署与运维方案》§4.1 方式 B 装
python3.12 --version && node --version && npm --version     # Node 是 v22.x；看不到时重开一个终端再试
supervisorctl version && age --version && ossutil --version && flock --version && git --version
```

### 7.2 拉代码

**① 只读部署钥匙**【命令】：

```bash
ssh-keygen -t ed25519 -N '' -C geo-deploy -f ~/.ssh/geo_deploy   # 服务器拉代码专用，没有密码短语
cat ~/.ssh/geo_deploy.pub                                         # 复制这一行（公钥，可以公开）
```

**② 加到仓库**【控制台】：GitHub 仓库 → Settings → Deploy keys → Add deploy key，粘贴公钥，**不勾「Allow write access」**。

**③ 克隆**【命令】：

```bash
ssh-keyscan github.com >> ~/.ssh/known_hosts        # 记下 GitHub 的主机指纹（可与 GitHub 文档公布的对照）
mkdir -p /www/wwwroot && cd /www/wwwroot
GIT_SSH_COMMAND='ssh -i ~/.ssh/geo_deploy' git clone git@github.com:feipanya/geo.git geo
cd geo && git config core.sshCommand 'ssh -i ~/.ssh/geo_deploy'   # 之后部署脚本 git fetch 用同一把只读钥匙
mkdir -p logs
```

**验证**：`git log --oneline -1` 是 main 上最新的提交；`git status` 显示工作区干净。

### 7.3 PostgreSQL（Docker）

用命令而不是宝塔的 Docker 页面建容器：数据库密码要直接生成进文件、不在屏幕上出现；只绑本机、共享内存 1GB、时区这些参数都写在仓库的 compose 文件里，迁移到新机器时原样带走。建好后可以在宝塔「Docker → 容器」里看它的状态与日志。

**① 起容器**【命令】：

```bash
mkdir -p /www/geo-data && cp /www/wwwroot/geo/deploy/docker-compose.yml /www/geo-data/
cd /www/geo-data
( umask 077 && python3 -c 'import secrets; print("PG_PASSWORD=" + secrets.token_urlsafe(32))' > .env )   # 密码直接写进文件
docker compose up -d
until docker exec geo-pg pg_isready -U postgres -d geo; do sleep 2; done; sleep 5   # 第一次启动要初始化，初始化完还会重启一次
docker exec geo-pg psql -U postgres -d geo -c "CREATE EXTENSION IF NOT EXISTS vector; SELECT extversion FROM pg_extension WHERE extname = 'vector';"
```

**② 固定镜像版本**【面板】「文件」→ 进 `/www/geo-data/` → 编辑 `docker-compose.yml`：把 `image: pgvector/pgvector:pg16` 改成上面查到的版本，如查到 `0.8.1` 就写 `pgvector/pgvector:0.8.1-pg16`，保存。然后【命令】`cd /www/geo-data && docker compose up -d`（换的是同一个版本的镜像，数据在卷里不受影响）。**镜像 tag 必须固定**，迁移到新机器、部署脚本起临时测试库都用同一个 tag。

**验证**【命令】（《部署与运维方案》§4.4 五项）：

```bash
docker exec geo-pg df -h /dev/shm                                  # 1.0G，不是 64M
docker exec geo-pg uname -m                                        # aarch64
docker exec geo-pg psql -U postgres -d geo -c "SHOW shared_buffers; SHOW timezone;"   # 3GB、Asia/Shanghai
docker inspect -f '{{.Config.Image}}' geo-pg                       # 是固定的版本 tag，不是 pg16
ss -tlnp | grep 5432                                               # 只有 127.0.0.1:5432；出现 0.0.0.0 立刻停容器
```

【面板】「Docker → 容器」里 `geo-pg` 是运行中。

### 7.4 Redis

**① 生成密码**【命令】（只含字母、数字、`-`、`_`，写进连接串不用转义）：

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

**② 改配置**【面板】「软件商店 → Redis → 设置 → 配置文件」：下面每一项在文件里找到对应的行改成这个值（已有的改、没有的加到文件末尾，同一项不要留两行），保存：

```ini
bind 127.0.0.1
requirepass <上一步生成的密码>
rename-command CONFIG ""
rename-command FLUSHALL ""
maxmemory 1gb
maxmemory-policy noeviction
```

为什么这样配见《部署与运维方案》§7：Redis 无密码、监听公网是最常见的入侵路径；队列与缓存共用时只能 `noeviction`，否则内存满时静默丢任务。禁用 `CONFIG` 后，宝塔 Redis 设置里个别页面（如性能调整）可能读不出数据，属正常。

**③ 重启**【面板】Redis 设置 → 服务 → 重启。

**验证**【命令】（密码用 `read -s` 输入，不显示、不进命令历史；不要用 `redis-cli -a 密码`）：

```bash
ss -tlnp | grep 6379                              # 只有 127.0.0.1:6379
read -rsp 'Redis 密码：' REDISCLI_AUTH && export REDISCLI_AUTH && echo
redis-cli ping                                    # PONG（redis-cli 不在 PATH 时用 /www/server/redis/src/redis-cli）
redis-cli info memory | grep maxmemory_policy     # maxmemory_policy:noeviction
redis-cli config get maxmemory                    # 报 unknown command，说明 CONFIG 已禁用
unset REDISCLI_AUTH
```

### 7.5 虚拟环境与 `.env`

**① 装依赖、生成 `.env`**【命令】：

```bash
cd /www/wwwroot/geo
python3.12 -m venv venv
venv/bin/pip install -r requirements-dev.txt     # 版本全部由 constraints.txt 锁定；多出来的 pytest 是部署前越权测试用的
venv/bin/python scripts/init_env.py              # 生成密钥、拼好三个连接串，屏幕上不显示任何值
```

`init_env.py` 做的事：`.env` 不存在时从 `.env.example` 复制（权限 600）；生成 `JWT_SECRET`、`MFA_ENCRYPTION_KEY`、`CALLBACK_SECRET`、`GEO_APP_PASSWORD`；拼好 `DATABASE_URL`（用 `GEO_APP_PASSWORD`）、`MIGRATION_DATABASE_URL`（读 `/www/geo-data/.env` 的 `PG_PASSWORD`）、`REDIS_URL`（读宝塔 Redis 配置文件里的 `requirepass`）。**只填空着的或还是占位值的项，已有的值一个都不改**（`MFA_ENCRYPTION_KEY` 换了所有人的 MFA 都解不开、`GEO_APP_PASSWORD` 建库后换了应用就连不上），所以随时可以重跑。输出里出现「没填上」时，按提示先做那一步（§7.3 或 §7.4）再重跑。

**② 填其余配置**【面板】「文件」→ 进 `/www/wwwroot/geo/` → 编辑 `.env`（看不到这个文件时，在文件管理器的设置里勾选「显示隐藏文件」）。值写在 `=` 后面，行尾的 `# 注释` 可以留着（应用与备份脚本都不把它当成值）：

| 分组 | 配置项 | 填什么 |
|---|---|---|
| 运行 | `ENV` | 改成 `production`（生产规则：检测数据源必须显式配置、大模型不能是 Mock、存储必须是 OSS，缺了启动即失败并列出缺什么） |
| 登录 | `COOKIE_SECURE` | 保持 `true` |
| 检测与回调 | `GEO_PROVIDER`、`PUBLIC_BASE_URL` | `molizhishu`、`https://你的域名`。模力指数适配器接入（B-02）前，依赖它的计划任务先不加（§7.10） |
| 大模型 | `ANTHROPIC_API_KEY` 或 `LLM_OPENAI_COMPAT`；可选 `EMBEDDING_PROVIDER`、`EMBEDDING_MODEL` | `LLM_BACKEND` 留空 |
| 存储 | `STORAGE_BACKEND`、`OSS_ENDPOINT`、`OSS_REGION`、`OSS_BUCKET`、`OSS_ACCESS_KEY_ID`、`OSS_ACCESS_KEY_SECRET` | `oss`；截图 bucket 与 `geo-app` 子账号的 AccessKey；`OSS_REGION` 按阿里云 S3 兼容文档核对（《部署与运维方案》§9） |
| 告警 | `ALERT_WECOM_WEBHOOK` / `ALERT_FEISHU_WEBHOOK`（开了签名校验再加 `ALERT_FEISHU_SECRET`）/ `ALERT_EMAIL_TO` + `SMTP_*` | 至少一个渠道；邮件要 `SMTP_HOST` 与 `SMTP_FROM` 配齐 |
| 备份 | `BACKUP_AGE_RECIPIENT`、`BACKUP_OSS_BUCKET` | §7.0 ④ 的公钥（`age1` 开头）、备份 bucket 名 |
| 监控 | `SENTRY_DSN`（可选）；`HEARTBEAT_URL_*` | 心跳地址在 §7.10 填 |

`DATABASE_URL`、`MIGRATION_DATABASE_URL`、`REDIS_URL`、`GEO_APP_PASSWORD`、`JWT_SECRET`、`MFA_ENCRYPTION_KEY`、`CALLBACK_SECRET` 已由脚本填好，**不要改**。

**验证**【命令】：

```bash
ls -l .env                                  # -rw------- root root；不是的话 chmod 600 .env
venv/bin/python -m app.cli preflight        # 「配置」组没有 ✗；缺必填项时直接列出缺什么
```

数据库还没建，这时「数据库」组报连不上是正常的。

### 7.6 建库、导入 prompt、第一个 owner

**【命令】**：

```bash
cd /www/wwwroot/geo
venv/bin/alembic upgrade head                      # 用迁移角色建 geo_app、全部表与分区，一次到最新
venv/bin/python -m app.cli sync-prompts            # 导入 prompt 基线
venv/bin/python -m app.cli create-owner --email 你的邮箱   # 打印一次性邀请 token（72 小时有效，只显示这一次，先记下）
```

**验证**【命令】：

```bash
docker exec -i geo-pg psql -U postgres -d geo < scripts/check_privileges.sql   # 四条都是 0 行 / f
venv/bin/python -m app.cli preflight                                          # 「数据库」组全部 ✓
```

### 7.7 前端与 Nginx

**① 构建前端**【命令】：

```bash
cd /www/wwwroot/geo/web && npm ci && npm run build && cd ..
venv/bin/python scripts/check_client_bundle.py    # 客户入口的包里没有系统名与管理端接口路径
```

**② 建站**【面板】「网站 → 添加站点」（PHP 项目）：域名填你的域名；**根目录先用宝塔默认的**（`/www/wwwroot/你的域名`），下面第 ④ 步再改；FTP、数据库都选不创建；PHP 版本选「纯静态」。

**③ 申请证书**【面板】站点的「设置 → SSL → Let's Encrypt」：验证方式「文件验证」，勾选域名，申请；成功后打开「强制 HTTPS」。证书由宝塔自动续签，它自带的续签计划任务不要删。

**④ 改网站目录**【面板】站点的「设置 → 网站目录」：**先关掉「防跨站攻击（open_basedir）」并保存**，再把网站目录改成 `/www/wwwroot/geo/web/dist`，运行目录保持 `/`，保存。

顺序不能反：「防跨站攻击」开着时，宝塔会在网站目录里写一个 `.user.ini` 并加上不可删除属性，部署脚本替换前端时删不掉旧目录，部署失败。【命令】确认一下：

```bash
ls -la /www/wwwroot/geo/web/dist | grep user.ini    # 应没有输出
# 有的话：chattr -i /www/wwwroot/geo/web/dist/.user.ini && rm /www/wwwroot/geo/web/dist/.user.ini
```

**⑤ 改站点配置**【面板】先在「文件」里进 `/www/wwwroot/geo/deploy/`，打开 `nginx-site.conf`（里面分「第一段」「第二段」）；再到站点的「设置 → 配置文件」，宝塔生成的内容不要整个替换（证书、HTTPS 跳转、日志路径都归它管），只改三处：

1. 「第一段」（`limit_req_zone` 那一行）粘到配置文件最顶上、第一个 `server` 之前
2. 删掉宝塔自带的这两段（它们按扩展名匹配，会把前端文件的长缓存改成 12 小时）：
   - `location ~ .*\.(gif|jpg|jpeg|png|bmp|swf)$ { … }`
   - `location ~ .*\.(js|css)?$ { … }`
3. 「第二段」（从 `# ---- GEO 开始 ----` 到 `# ---- GEO 结束 ----`）粘进 `server { }` 里面，放在 `access_log` 那几行之前

保存（宝塔会先检查配置，有错不会生效，按提示改）。站点的「反向代理」「伪静态」功能不要用：它们会另外加 location，与粘进去的冲突。

**验证**【命令】（API 还没起，这时 `/api/` 返回 502 是正常的）：

```bash
curl -sI https://你的域名/ | grep -i content-security-policy              # 有安全头
curl -s https://你的域名/c/login | grep -o 'assets/client-[^"]*'          # 客户视图入口（client.html），不是管理端
curl -sI "https://你的域名/assets/$(ls web/dist/assets | grep -m1 '\.js$')" | grep -i cache-control   # 含 public, immutable
```

浏览器打开 `https://你的域名/` 是管理端登录页，`https://你的域名/c/login` 是客户视图的登录页。

### 7.8 API 与 Worker（Supervisor）

用 `apt` 装的系统 Supervisor（§7.1 已装），不用宝塔的「进程守护管理器」或「Python 项目管理器」：前者的表单填不了 `environment`、`stopwaitsecs`，后者另建虚拟环境、自己管进程，两者的重启方式也都不是部署脚本调用的 `supervisorctl restart geo-api geo-worker`。

**【命令】**：

```bash
cp /www/wwwroot/geo/deploy/supervisor/geo.conf /etc/supervisor/conf.d/geo.conf
supervisorctl reread && supervisorctl update
```

配置文件里每一项为什么这样写，见文件里的注释：只监听本机、不记访问日志（回调路径里有密钥）、从 Nginx 的 `X-Forwarded-For` 还原真实 IP（登录限流按它算）、Worker 用 gevent 协程池、重启时给正在跑的任务一分钟收尾、日志写到 `logs/` 并自动轮转。

**验证**【命令】：

```bash
supervisorctl status                                   # geo-api、geo-worker 都是 RUNNING
curl -s http://127.0.0.1:8000/api/health               # {"status":"ok"}
curl -s https://你的域名/api/health                    # 经 Nginx 也通
cd /www/wwwroot/geo && venv/bin/celery -A app.tasks.celery_app inspect ping   # 有 pong
```

**第一个 owner 登录**【浏览器】：打开 `https://你的域名/invite`，填 §7.6 的 token，设密码、绑定 MFA，**恢复码离线保存**（MFA 设备丢了只能靠它或 §3.13）。

### 7.9 备份与第一次恢复演练

先把备份跑通，再加计划任务（§7.10）——否则当天凌晨 05:00 的备份任务就会失败告警。

**【命令】**：

```bash
ossutil config            # 交互式：Endpoint 与 AccessKey 填 geo-backup 子账号的（新版还会问 Region）
chmod 600 ~/.ossutilconfig
cd /www/wwwroot/geo && bash scripts/backup.sh
```

备份子账号的凭证只在 ossutil 自己的配置文件里，不进 `.env`、应用也拿不到。

**验证**：

- 【命令】输出「备份完成」；再试删刚上传的文件，应被拒绝（这个子账号只能写）：`ossutil rm oss://<备份bucket>/geo/<刚上传的文件名>` 报 AccessDenied
- 【浏览器】管理端「系统管理 → 备份与分区」有一条成功记录
- 【控制台】OSS 控制台里备份 bucket 下有 `geo/geo_日期.dump.age` 与 `geo/geo_config_日期.tar.gz.age`

**第一次恢复演练**【你自己的电脑】：按 §5.2 做一遍（用你自己的阿里云账号下载、用私钥解密、恢复到临时容器、核对行数与权限），做完在「备份与分区」页登记。没演练过的备份不算备份。

### 7.10 计划任务与外部心跳

**① 打印要填的内容**【命令】：

```bash
cd /www/wwwroot/geo && venv/bin/python -m app.cli crontab --baota
```

宝塔不收 cron 表达式，这条命令按「添加任务」表单的字段逐条打印：任务名称、执行周期（已换算成宝塔的选法）、脚本内容、对应的心跳变量与宽限。「周一、周四」「每月 1、15 日」这类已拆成两条。

**② 逐条添加**【面板】「计划任务 → 添加任务」：任务类型选「Shell 脚本」，执行用户选 root（有这一项时），任务名称、执行周期、脚本内容按输出填（脚本内容整行复制）。B-02 接入前一共 11 条；依赖检测数据源的 7 个（四个入队、余额检查、每日对账、归因预生成兜底）输出里单独点名，**先不加**——模力指数适配器接入前它们一跑就失败（M7 实测），接入后重新运行这条命令按同样方式加上。

加完后在计划任务列表里，对「geo 待完成任务轮询」点「执行」立即跑一次，再点「日志」看输出：没有报错就说明脚本内容、路径、`.env` 都对。

**③ 心跳检查**【控制台】：在心跳服务里给每个任务建一个检查（拆成两条的共用一个）：周期选 cron 表达式、填输出里的 cron，时区选 `Asia/Shanghai`，宽限按输出填；复制它的 ping 地址。

**④ 填心跳地址**【面板】编辑 `/www/wwwroot/geo/.env`，把每个 ping 地址填进输出里写的那个 `HEARTBEAT_URL_*`。计划任务每次运行都重新读 `.env`，不用重启。

**验证**：【命令】`venv/bin/python -m app.cli preflight` 的「计划任务心跳」✓；【控制台】过几分钟，心跳服务里「待完成任务轮询」「卡住的异步任务清扫」变绿。

### 7.11 外部服务实测

- [ ] 【命令】`venv/bin/python -m app.cli llm-smoke`：每个路由都「成功」（会产生极少量费用）；配了 embedding 的接着跑 `venv/bin/python -m app.cli reembed`；`system_setting.llm_prices` 里的汇率按实际修正
- [ ] 【命令】`venv/bin/python -m app.cli alert-test`：每个渠道都是 `ok`；再按 §3.15 的告警链路实测清单做一遍（含在宝塔里停用一个计划任务、等心跳服务告警，然后启用回来）
- [ ] 对象存储：`preflight` 的「对象存储」✓ 已经试过写、读、列举、签名链接、删除；再【浏览器】建一个测试客户，在「客户数据」页导出一次并下载（大文件的分片上传与流式读取），然后【命令】`venv/bin/python -m app.cli purge-exports`
- [ ] 【控制台】Uptime 监控：境内节点监控 `https://你的域名/api/health`（跨境线路的波动在服务器上看不到）

### 7.12 最后一步：完整跑一遍部署脚本

**【命令】**：

```bash
cd /www/wwwroot/geo
venv/bin/python -m app.cli preflight    # 不能有 ✗；「检测数据源」的提醒在 B-02 接入前是正常的
bash deploy/deploy.sh                    # 没有新提交也照常走一遍：越权测试（临时容器）、构建、迁移（无变化）、重启、自检
```

再按 §6 上线前检查清单逐条打勾。

开第一个客户账号之前：「交付与白标」设全局交付品牌（名称与 logo）；按客户设报告周期与推送渠道，发测试消息前先跟客户打招呼；「用户与权限」发客户邀请（链接是 `/c/invite?token=…`）。正式承接客户还要等 B-02 接入、跑完 M1 门槛（《总索引》「下一步」）。

### 7.13 首次部署不用做的

- 各里程碑上线清单里的「备份后 `alembic upgrade head`（迁移 0xx）」「装新依赖」「导入新 prompt」：§7.5、§7.6 一次做完
- M5 的「已配过 webhook 的服务器换机器人地址、清理旧日志」：只针对 M5 之前就上线过的服务器
- M6 的「之前手动改成已归档的客户」：新库里没有

---

## 8. 待补充

M1 上线后，把实际踩到的坑补进来。**每次故障处理完，花五分钟把过程写进本文档**——这是这份文档唯一的成长方式。

- [ ] 跨境线路波动的实际表现与阈值
- [ ] 各平台检测耗时的实际分布
- [ ] 供应商侧故障的典型症状
- [ ] 常见误报告警与阈值调整记录

---

*2026-09-09 · 配套《部署与运维方案》*