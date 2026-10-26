# GEO 系统 · 数据库设计

> PostgreSQL 16 + pgvector · 配套《技术方案》《开发执行方案》
> 所有变更走 Alembic 迁移，禁止手改生产库。
> 更新于 2026-10-10。第一轮：修正 `geo_app` 授权与分区子表权限、`consumer_task_id` 格式、`kb_chunk` 向量索引时机、分区函数的迁移位置与 `::DATE` 调用；新增 §5.1 权限自检、`raw_answer` 子任务唯一索引。
> 第二轮：租户表复合外键（§3.4）、补齐枚举 CHECK、实际监测模式判定规则、`answer_effective` 校正有效值视图、MFA 恢复码与密钥加密、新增 `direction_analysis` / `report` / `async_job` 表、自检 ④。
> 本文全部 DDL 已在 PostgreSQL 16 + pgvector 上按 §8 迁移顺序完整跑通，§5.1 自检通过。
> 更新于 2026-10-13（M3：新增 §4 ⑨ 迁移 012——归因结果的状态与结构化输出、候选池来源平台、本地模型补算标记、路由参数、内容任务去重索引）。2026-10-15（M4：新增 §4 ⑩ 迁移 013——知识库处理结果、候选池接入语义扩展、文章生成与检测结果、修改快照、发布排期、备份与恢复演练记录）。2026-10-19（M5：新增 §4 ⑫ 迁移 015——账号分列约束、告警重推次数、复盘报告数据快照、客户交付设置）。

---

## 1. 设计约定

| 项 | 约定 |
|---|---|
| 表名 | 单数、snake_case（`brand` 而非 `brands`） |
| 主键 | `BIGINT GENERATED ALWAYS AS IDENTITY`。分区表主键必须含分区键 |
| 时间 | **一律 `TIMESTAMPTZ`**，禁用 `TIMESTAMP` |
| 业务日期 | `run_date DATE`，**按北京时间计算**（"昨天的检测结果"是业务日期，不是时间戳） |
| 金额 | **`NUMERIC(12,4)`**，禁用 float |
| 多租户 | 所有业务表带 `workspace_id BIGINT NOT NULL` + RLS |
| 软删除 | 用户可见实体用 `deleted_at TIMESTAMPTZ NULL` |
| 枚举 | 用 `TEXT` + `CHECK` 约束，不用 PG ENUM（改起来要 DDL） |
| 审计 | `created_at` / `updated_at` 全表标配 |

**必需扩展**：

```sql
CREATE EXTENSION IF NOT EXISTS vector;      -- pgvector，知识库 RAG
CREATE EXTENSION IF NOT EXISTS citext;      -- 大小写不敏感邮箱
CREATE EXTENSION IF NOT EXISTS pg_trgm;     -- 模糊搜索
```

**专用应用角色**（RLS 前提）：

```sql
-- 001 由「迁移角色」执行（当前方案即 postgres）
CREATE ROLE geo_app LOGIN PASSWORD '...';
-- 关键：表的 owner 默认绕过 RLS，所以应用必须用非 owner 角色连接
GRANT USAGE ON SCHEMA public TO geo_app;

-- ⚠️ 不能用 GRANT ... ON ALL TABLES：它只作用于执行那一刻已存在的表。
--    001 执行时一张业务表都没有，002 之后建的表 geo_app 会全部 permission denied（已实测）。
--    改用默认权限：此后由迁移角色创建的表/序列自动授权给 geo_app。
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO geo_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO geo_app;
```

**两条纪律**：

1. **默认权限只对「执行 `ALTER DEFAULT PRIVILEGES` 的角色」后续创建的对象生效。** 所有 Alembic 迁移、月度建分区任务都必须用同一个迁移角色执行；换个角色建的表，geo_app 照样没权限。
2. **分区子表必须收回 geo_app 的全部权限**（由 §6 的 `create_monthly_partitions()` 统一处理）。默认权限会把子分区也授给 geo_app，而**直接查询子分区既不经过父表的 RLS 策略，也不受父表上 `REVOKE` 的约束**——已实测：直查 `raw_answer_YYYYMM` 可读到其他客户的数据，直接 `DELETE FROM audit_log_YYYYMM` 可清空审计日志。收回后 geo_app 只能经父表访问，RLS 与 append-only 才真正生效。

---

## 2. 领域划分

```
① 租户与账号   workspace / app_user / user_workspace_role / invitation
              user_session / mfa_recovery_code / audit_log
② 品牌与知识   brand / brand_alias / competitor / competitor_alias / product
              industry_category / owned_domain ★ / brand_guideline
              direction_analysis / kb_document / kb_chunk
③ 问题与词库   cluster / keyword / question / question_candidate
④ 监测         platform_dict / region_dict / price_table ★ / monitor_config
              provider_task ★ / provider_subtask
              raw_answer ★★ / answer_reference ★ / answer_brand_ranking
              answer_keyword_eval / answer_video
⑤ 成本         cost_record / daily_cost_summary / reconciliation_log
⑥ 分析         diagnosis / attribution_analysis / search_keyword_stat
              source_platform_weight / correction / answer_effective（视图）★ / report
⑦ 内容         article / article_revision / article_url ★
              publish_account / publish_plan
⑧ 系统         alert_rule / alert_log / prompt_template / llm_route_config
              llm_call_log / provider_config / system_setting / async_job
```

---

## 3. 三个关键设计决策

### 3.1 `answer_reference` 合并了 referenceList 和 citationList

API 返回两个列表，`citationList ⊂ referenceList`。**不建两张表**，合并成一张用 `is_cited BOOLEAN` 区分。

理由：分两表会重复存储同一条信源，且四象限诊断要 join 两次；合并后一个 `WHERE is_cited` 就能切分，索引也更省。

### 3.2 事实表与其子表用同一分区键

`raw_answer` 按 `run_date` 月度分区，**`answer_reference` / `answer_brand_ranking` / `answer_keyword_eval` / `answer_video` 也带 `run_date` 并按同键分区**。

理由：跨分区 JOIN 才能分区裁剪；归档时同一个月的表一起 `DETACH`，原子且秒级。代价是子表冗余一个 `run_date` 字段，值得。

### 3.3 `raw_response` JSONB 全量保留

即便字段已经抽列，原始响应仍完整存 JSONB。

理由：① API 以后加字段不用改表；② 解析逻辑升级后可拿历史数据全量重跑；③ 客户争议时的原始证据。代价是约 1.5× 存储冗余——磁盘不是瓶颈（见技术方案 §5），值得。

### 3.4 租户表之间的外键一律带 `workspace_id`

PostgreSQL 的外键检查**按设计绕过 RLS**。单列外键 `brand_id REFERENCES brand(id)` 只校验"这个 id 存在"，不校验"属于同一个客户"——已实测：workspace 1 的会话可以把别名挂到 workspace 2 的品牌上，RLS 不拦。

做法：被引用的租户表加 `UNIQUE (id, workspace_id)`，子表用复合外键 `FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id)`。跨客户引用在数据库层直接被拒。

- `ON DELETE SET NULL` 必须写列名，如 `ON DELETE SET NULL (cluster_id)`（PG 15+），否则会把 `workspace_id` 也置空而违反 NOT NULL
- 没有外键的跨表引用（如 `raw_answer.question_id`）只由后台管道写入；**凡是用户提交的 id，写入前先在作用域 session 里把被引用行读出来**（读受 RLS 约束，读不到即 404），再写入
- 由 §5.1 自检 ④ 持续保证，新加表时漏了会被拦下

---

## 4. DDL

### ① 租户与账号

```sql
-- 客户（租户）
CREATE TABLE workspace (
  id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name              TEXT NOT NULL,
  slug              TEXT NOT NULL UNIQUE,
  industry          TEXT,
  status            TEXT NOT NULL DEFAULT 'trial'
                    CHECK (status IN ('trial','active','suspended','terminated','archived')),
  contact_name      TEXT,
  contact_email     CITEXT,
  -- 套餐（成本中心算毛利要用）
  plan_name         TEXT,
  monthly_quota     INTEGER,                       -- 月度检测次数上限
  service_fee       NUMERIC(12,2),                 -- 月服务费 ★ 用于"监测成本/服务费"占比
  service_start     DATE,
  service_end       DATE,
  quota_action      TEXT NOT NULL DEFAULT 'alert'
                    CHECK (quota_action IN ('alert','downgrade','stop')),
  data_retain_days  INTEGER NOT NULL DEFAULT 90,   -- 终止后数据保留期
  note              TEXT,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at        TIMESTAMPTZ
);
CREATE INDEX ix_workspace_status ON workspace(status) WHERE deleted_at IS NULL;
CREATE INDEX ix_workspace_service_end ON workspace(service_end) WHERE status = 'active';

-- 用户（user 是保留字，用 app_user）
CREATE TABLE app_user (
  id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email             CITEXT NOT NULL UNIQUE,
  password_hash     TEXT,                          -- 邀请未接受时为 NULL
  display_name      TEXT NOT NULL,
  user_type         TEXT NOT NULL CHECK (user_type IN ('internal','client')),
  is_active         BOOLEAN NOT NULL DEFAULT TRUE,
  mfa_enabled       BOOLEAN NOT NULL DEFAULT FALSE,
  mfa_secret_enc    TEXT,                          -- TOTP 密钥，应用层加密（MFA_ENCRYPTION_KEY），绝不存明文
  failed_attempts   SMALLINT NOT NULL DEFAULT 0,
  locked_until      TIMESTAMPTZ,
  last_login_at     TIMESTAMPTZ,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at        TIMESTAMPTZ
);

-- 用户 × 客户 × 角色。workspace_id 为 NULL 表示全局（owner）
CREATE TABLE user_workspace_role (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id       BIGINT NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  workspace_id  BIGINT REFERENCES workspace(id) ON DELETE CASCADE,
  role          TEXT NOT NULL CHECK (role IN ('owner','operator','reviewer','client')),
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_uwr ON user_workspace_role(user_id, COALESCE(workspace_id,0), role);
CREATE INDEX ix_uwr_ws ON user_workspace_role(workspace_id);

-- 邀请（不允许管理员代设密码）
CREATE TABLE invitation (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email         CITEXT NOT NULL,
  workspace_id  BIGINT REFERENCES workspace(id) ON DELETE CASCADE,
  role          TEXT NOT NULL CHECK (role IN ('owner','operator','reviewer','client')),
  token_hash    TEXT NOT NULL UNIQUE,
  invited_by    BIGINT REFERENCES app_user(id),
  expires_at    TIMESTAMPTZ NOT NULL,
  accepted_at   TIMESTAMPTZ,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 会话（支持强制下线）
CREATE TABLE user_session (
  id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id             BIGINT NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  refresh_token_hash  TEXT NOT NULL UNIQUE,
  ip                  INET,
  user_agent          TEXT,
  expires_at          TIMESTAMPTZ NOT NULL,
  revoked_at          TIMESTAMPTZ,
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_session_user ON user_session(user_id) WHERE revoked_at IS NULL;

-- MFA 恢复码：开启 MFA 时生成 10 个，只展示一次，只存哈希，每个只能用一次
-- （owner 强制 MFA 且只有一个 owner，手机丢失时这是除 CLI 重置外唯一的进入方式）
CREATE TABLE mfa_recovery_code (
  id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id     BIGINT NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  code_hash   TEXT NOT NULL,
  used_at     TIMESTAMPTZ,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_mfa_code_user ON mfa_recovery_code(user_id) WHERE used_at IS NULL;

-- 审计日志：append-only，按月分区
CREATE TABLE audit_log (
  id            BIGINT GENERATED ALWAYS AS IDENTITY,
  occurred_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  log_month     DATE NOT NULL,                     -- 分区键
  user_id       BIGINT,
  user_email    TEXT,                              -- 冗余，用户删除后仍可追溯
  workspace_id  BIGINT,
  action        TEXT NOT NULL,                     -- login/logout/login_failed/export/
                                                   -- permission_change/config_change/delete/view_client_data/
                                                   -- mfa_reset/recovery_code_used（刻意不加 CHECK：新动作不能因约束写不进审计）
  object_type   TEXT,
  object_id     TEXT,
  detail        JSONB,
  ip            INET,
  user_agent    TEXT,
  PRIMARY KEY (id, log_month)
) PARTITION BY RANGE (log_month);

CREATE INDEX ix_audit_ws_time  ON audit_log(workspace_id, occurred_at DESC);
CREATE INDEX ix_audit_user_time ON audit_log(user_id, occurred_at DESC);
CREATE INDEX ix_audit_action   ON audit_log(action, occurred_at DESC);

-- ★ 审计日志不可篡改（父表；各月子分区的权限由 create_monthly_partitions() 全部收回）
REVOKE UPDATE, DELETE ON audit_log FROM geo_app;
```

### ② 品牌与知识

```sql
CREATE TABLE brand (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  name          TEXT NOT NULL,
  domain        TEXT,
  company       TEXT,
  intro         TEXT,
  audience      TEXT[],
  image_urls    TEXT[],
  is_active     BOOLEAN NOT NULL DEFAULT TRUE,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at    TIMESTAMPTZ,
  CONSTRAINT uq_brand_ws UNIQUE (id, workspace_id)   -- 供子表复合外键引用
);
CREATE INDEX ix_brand_ws ON brand(workspace_id) WHERE deleted_at IS NULL;

-- 品牌别名 → API 的 monitorKeywordAliases
CREATE TABLE brand_alias (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  alias         TEXT NOT NULL,
  is_primary    BOOLEAN NOT NULL DEFAULT FALSE,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (brand_id, alias),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

-- 产品（竞品按产品维度对标，借鉴模力指数的设计）
CREATE TABLE product (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  name          TEXT NOT NULL,
  description   TEXT,
  category      TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at    TIMESTAMPTZ,
  CONSTRAINT uq_product_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

CREATE TABLE competitor (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  vs_product_id BIGINT,  -- 在哪个产品上对标
  name          TEXT NOT NULL,
  intro         TEXT,
  domains       TEXT[],                            -- 竞品域名，用于信源三色标记
  is_auto_found BOOLEAN NOT NULL DEFAULT FALSE,    -- 来自 allRankings 自动发现
  is_confirmed  BOOLEAN NOT NULL DEFAULT TRUE,     -- 自动发现的需人工确认
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at    TIMESTAMPTZ,
  CONSTRAINT uq_competitor_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE,
  FOREIGN KEY (vs_product_id, workspace_id) REFERENCES product(id, workspace_id) ON DELETE SET NULL (vs_product_id)
);
CREATE INDEX ix_competitor_brand ON competitor(brand_id) WHERE deleted_at IS NULL;

CREATE TABLE competitor_alias (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  competitor_id BIGINT NOT NULL,
  alias         TEXT NOT NULL,
  UNIQUE (competitor_id, alias),
  FOREIGN KEY (competitor_id, workspace_id) REFERENCES competitor(id, workspace_id) ON DELETE CASCADE
);

CREATE TABLE industry_category (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  name          TEXT NOT NULL,
  sort_order    INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

-- ★★ 自有内容域名清单 —— 信源四象限诊断的前提
CREATE TABLE owned_domain (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  domain        TEXT NOT NULL,                     -- 如 zhuanlan.zhihu.com
  url_prefix    TEXT,                              -- 可选：限定到账号路径
  platform_type TEXT NOT NULL CHECK (platform_type IN
                ('official_site','wechat_mp','zhihu','baijiahao','bilibili','toutiao','other')),
  account_name  TEXT,
  note          TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX ix_owned_domain_lookup ON owned_domain(workspace_id, domain);

-- 品牌口径与禁用语，文章生成 Agent 要读
CREATE TABLE brand_guideline (
  id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id    BIGINT NOT NULL,
  brand_id        BIGINT NOT NULL UNIQUE,
  tone            TEXT,
  must_include    TEXT[],
  forbidden_words TEXT[],
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

-- 客户方向分析（P2）：客群 / 场景 / 业务方向。每次分析存一个新版本，页面取最新一版
CREATE TABLE direction_analysis (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id   BIGINT NOT NULL,
  brand_id       BIGINT NOT NULL,
  audiences      JSONB,                            -- [{name, profile, concerns, typical_questions[]}]
  scenarios      JSONB,                            -- [{name, description, priority}]
  directions     JSONB,                            -- 业务方向优先级
  model          TEXT,
  prompt_version TEXT,
  job_id         BIGINT,                           -- 关联 async_job.id
  created_by     BIGINT REFERENCES app_user(id),
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX ix_direction_brand ON direction_analysis(brand_id, created_at DESC);

-- 知识库（P2）
CREATE TABLE kb_document (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  title         TEXT NOT NULL,
  source_type   TEXT CHECK (source_type IN ('upload','url','manual')),
  oss_key       TEXT,
  status        TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','processing','ready','failed')),
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT uq_kb_document_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

CREATE TABLE kb_chunk (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  document_id   BIGINT NOT NULL,
  chunk_index   INTEGER NOT NULL,
  content       TEXT NOT NULL,
  token_count   INTEGER,
  embedding     vector(1024),                      -- 维度按所选 embedding 模型调整
  FOREIGN KEY (document_id, workspace_id) REFERENCES kb_document(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX ix_kb_chunk_doc ON kb_chunk(document_id);

-- 向量索引【不在初始迁移里建】：小数据集顺序扫描更快，且结果精确。
-- 等全表 chunk 达到十万级、或 RAG 检索 p95 > 100ms 时，单独起一个迁移再建：
--   CREATE INDEX CONCURRENTLY ix_kb_chunk_vec ON kb_chunk
--     USING hnsw (embedding vector_cosine_ops);
```

> 后续建 HNSW 时注意两点：① `CONCURRENTLY` 不能在事务里执行，Alembic 迁移中要包在 `op.get_context().autocommit_block()` 里；② 检索总会带 `workspace_id` / `brand_id` 过滤，HNSW 是先取近邻再过滤，过滤后可能不足 k 条——pgvector ≥ 0.8 可开 `hnsw.iterative_scan` 缓解，建索引前先确认镜像里的 pgvector 版本。

### ③ 问题与词库

```sql
CREATE TABLE cluster (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  name          TEXT NOT NULL,
  description   TEXT,
  sort_order    INTEGER NOT NULL DEFAULT 0,
  CONSTRAINT uq_cluster_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

CREATE TABLE keyword (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  term          TEXT NOT NULL,
  category      TEXT CHECK (category IN
                ('brand_core','scene_pain','competitor_compare','category_industry')),
  heat          INTEGER,
  is_brand_word BOOLEAN NOT NULL DEFAULT FALSE,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (brand_id, term),
  CONSTRAINT uq_keyword_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

CREATE TABLE question (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  cluster_id    BIGINT,
  keyword_id    BIGINT,
  text          TEXT NOT NULL,
  tier          TEXT NOT NULL DEFAULT 'longtail'
                CHECK (tier IN ('core','important','longtail','control')),
  use_reasoning BOOLEAN NOT NULL DEFAULT FALSE,    -- TRUE 时升级为 reasoning_search（贵一倍），规则见 §4 ④
  region_code   TEXT,
  heat          INTEGER,
  simhash       BIGINT,                            -- 相似度去重
  source        TEXT NOT NULL DEFAULT 'manual'
                CHECK (source IN ('manual','expand','recommended')),
  is_active     BOOLEAN NOT NULL DEFAULT TRUE,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at    TIMESTAMPTZ,
  CONSTRAINT uq_question_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE,
  FOREIGN KEY (cluster_id, workspace_id) REFERENCES cluster(id, workspace_id) ON DELETE SET NULL (cluster_id),
  FOREIGN KEY (keyword_id, workspace_id) REFERENCES keyword(id, workspace_id) ON DELETE SET NULL (keyword_id)
);
CREATE INDEX ix_question_sched ON question(workspace_id, tier, is_active)
  WHERE deleted_at IS NULL;
CREATE INDEX ix_question_simhash ON question(brand_id, simhash);

-- 候选问题池 ← recommendedQuestions 自动回流
CREATE TABLE question_candidate (
  id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id     BIGINT NOT NULL,
  brand_id         BIGINT NOT NULL,
  text             TEXT NOT NULL,
  source_platform  TEXT,
  occurrence_count INTEGER NOT NULL DEFAULT 1,
  first_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  status           TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending','adopted','rejected')),
  UNIQUE (brand_id, text),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);
```

### ④ 监测

```sql
-- 字典表（全局，无 workspace_id）
CREATE TABLE platform_dict (
  code               TEXT PRIMARY KEY,             -- doubao/yuanbao/deepseek/...
  name               TEXT NOT NULL,
  is_mobile          BOOLEAN NOT NULL DEFAULT FALSE,
  supports_reasoning BOOLEAN NOT NULL DEFAULT TRUE,
  is_enabled         BOOLEAN NOT NULL DEFAULT TRUE,
  sort_order         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE region_dict (
  code        TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  is_enabled  BOOLEAN NOT NULL DEFAULT TRUE
);

-- ★ 实测单价表：所有成本预估的基准
CREATE TABLE price_table (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  provider       TEXT NOT NULL,
  platform_code  TEXT NOT NULL,
  mode           TEXT NOT NULL CHECK (mode IN
                 ('standard','reasoning','search','reasoning_search')),
  unit_price     NUMERIC(10,4) NOT NULL,
  measured_at    TIMESTAMPTZ,
  sample_count   INTEGER,
  note           TEXT,
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (provider, platform_code, mode)
);

-- 客户级监测配置（按 tier）
CREATE TABLE monitor_config (
  id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id      BIGINT NOT NULL,
  brand_id          BIGINT NOT NULL,
  tier              TEXT NOT NULL CHECK (tier IN ('core','important','longtail','control')),
  platform_codes    TEXT[] NOT NULL,
  mode              TEXT NOT NULL                 -- 该层默认模式；单题可被 question.use_reasoning 升级
                    CHECK (mode IN ('search','reasoning_search')),   -- 无信源模式禁用（技术方案 §4）
  screenshot        SMALLINT NOT NULL DEFAULT 1 CHECK (screenshot IN (0,1,2)),
  dual_device       BOOLEAN NOT NULL DEFAULT FALSE,
  frequency_type    TEXT NOT NULL CHECK (frequency_type IN ('daily','weekly','monthly')),
  frequency_detail  JSONB,                         -- {"weekdays":[1,4]} / {"days":[1,15]}
  is_active         BOOLEAN NOT NULL DEFAULT TRUE,
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (brand_id, tier),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

-- ★★ 提交记录：幂等的核心
CREATE TABLE provider_task (
  id                    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id          BIGINT NOT NULL,
  brand_id              BIGINT NOT NULL,
  provider              TEXT NOT NULL DEFAULT 'molizhishu',
  consumer_task_id      TEXT NOT NULL,             -- 确定性生成，格式见表后说明
  provider_task_id      TEXT,                      -- API 返回的 taskId
  run_date              DATE NOT NULL,
  tier                  TEXT NOT NULL CHECK (tier IN ('core','important','longtail','control')),
  batch_seq             INTEGER NOT NULL,
  status                TEXT NOT NULL DEFAULT 'pending' CHECK (status IN
                        ('pending','submitting','submitted','processing','completed',
                         'partial_completed','failed','timeout','dead')),
  question_count        INTEGER,
  platform_count        INTEGER,
  subtask_count         INTEGER,
  estimated_cost        NUMERIC(12,4),
  actual_cost           NUMERIC(12,4),
  submitted_at          TIMESTAMPTZ,
  completed_at          TIMESTAMPTZ,
  last_polled_at        TIMESTAMPTZ,
  timeout_at            TIMESTAMPTZ,
  callback_received_at  TIMESTAMPTZ,
  retry_count           SMALLINT NOT NULL DEFAULT 0,
  error_code            TEXT,
  error_message         TEXT,
  created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  -- ★ 防重复扣费的第一道防线
  CONSTRAINT uq_consumer_task UNIQUE (provider, consumer_task_id),
  CONSTRAINT uq_provider_task_ws UNIQUE (id, workspace_id)   -- 供子表复合外键引用
);
CREATE INDEX ix_ptask_poll ON provider_task(status, last_polled_at)
  WHERE status IN ('submitted','processing');
CREATE INDEX ix_ptask_ws_date ON provider_task(workspace_id, run_date DESC);
```

**`consumer_task_id` 生成规则**（全系统唯一定义，代码与其他文档以此为准）：

```
{workspace_id}-{brand_id}-{run_date:YYYYMMDD}-{tier}-{batch_seq}[-m{n}]
例：12-35-20261010-core-1        定时任务
    12-35-20261010-core-1-m2     当天第 2 次手动补跑
```

- **必须含 `brand_id`**：一个 workspace 可以有多个品牌，`monitor_config` 按 `(brand_id, tier)` 配置。不带 `brand_id` 时，同一客户两个品牌同日同 tier 的第 1 批会生成同一个 ID，后提交的那个被 `uq_consumer_task` 当成重复**静默丢弃**
- **`batch_seq` 必须可复现**：按 `(mode, region_code, 平台集合)` 分组，组内按 `question_id` 升序每 50 题切一批，组按分组键排序后顺序编号（API 要求 region 单值）。同一天重复入队，切出的批次与序号完全一致，幂等才成立
- **手动补跑追加 `-m{n}`**（`n` 为当天该品牌该 tier 第几次手动触发）：否则与当天的定时任务撞 ID，补跑请求会被当成重复拒绝
- **重试沿用原 ID**（含提交超时后的重试）——这正是幂等要拦住的场景，绝不能为重试生成新 ID
- **提交前先认领**：`UPDATE ... SET status='submitting' WHERE id=:id AND status='pending'`，只有一个进程能认领成功。入队后的立即投递与 3 分钟轮询可能同时拿到同一个 pending 任务，不认领就会重复提交、重复扣费。认领后进程崩溃留下的 `submitting` 超过 5 分钟由轮询重置为 pending 并标记 `submit_timeout`，下次先按 consumerTaskId 查再决定是否重提
- **切批分组键含平台集合**：不支持深度思考的平台会把深度题降级为 search，同一题的平台可能分属两种模式，因此分组键是 (模式, 地域, 平台集合)，组内按 question_id 每 50 题一批

**实际监测模式的判定**（入队切批与成本预估必须用同一个函数）：

```
effective_mode(question, monitor_config, platform) =
    'search'            若 platform_dict.supports_reasoning = FALSE
    'reasoning_search'  若 question.use_reasoning = TRUE
    monitor_config.mode 其余情况（该层默认）
```

`use_reasoning` 只能把单题**升级**到深度模式，不能降级——「核心层 6 题深度 + 14 题普通」的配置是：核心层 `monitor_config.mode = 'search'`，其中 6 题 `use_reasoning = TRUE`。

```sql
CREATE TABLE provider_subtask (
  id                   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id         BIGINT NOT NULL,
  provider_task_id     BIGINT NOT NULL,
  provider_subtask_id  TEXT,
  question_id          BIGINT NOT NULL,
  platform_code        TEXT NOT NULL,
  mode                 TEXT NOT NULL CHECK (mode IN ('search','reasoning_search')),
  status               TEXT NOT NULL DEFAULT 'pending'
                       CHECK (status IN ('pending','processing','completed','failed')),
  fetched_at           TIMESTAMPTZ,
  error_message        TEXT,
  UNIQUE (provider_task_id, provider_subtask_id),
  FOREIGN KEY (provider_task_id, workspace_id) REFERENCES provider_task(id, workspace_id) ON DELETE CASCADE
);
```

#### 核心事实表（分区）

```sql
-- ★★★ raw_answer：唯一事实来源，按月分区
CREATE TABLE raw_answer (
  id                    BIGINT GENERATED ALWAYS AS IDENTITY,
  workspace_id          BIGINT NOT NULL,
  run_date              DATE   NOT NULL,           -- 分区键
  brand_id              BIGINT NOT NULL,
  question_id           BIGINT NOT NULL,
  provider_subtask_id   BIGINT,
  -- 来源可追溯（换 Provider 时标注数据断层）
  provider              TEXT NOT NULL,
  provider_version      TEXT,
  platform_code         TEXT NOT NULL,
  mode                  TEXT NOT NULL CHECK (mode IN
                        ('standard','reasoning','search','reasoning_search')),
  region_code           TEXT,
  -- 内容
  answer_text           TEXT,
  reasoning_text        TEXT,
  search_keywords       TEXT[],                    -- ★ 检索词图谱数据源
  recommended_questions TEXT[],                    -- ★ 语义扩展回流
  -- 判定
  mention_position      INTEGER,                   -- NULL = 未提及
  mention_context       TEXT,
  sentiment             TEXT CHECK (sentiment IN ('positive','negative','neutral')),
  category_ranking      JSONB,
  -- 存证
  screenshot_oss_key    TEXT,
  share_url             TEXT,
  probe_ip              INET,
  -- 成本
  cost                  NUMERIC(10,4),
  -- 原样保留
  raw_response          JSONB NOT NULL,
  completed_at          TIMESTAMPTZ,
  created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (id, run_date)
) PARTITION BY RANGE (run_date);

CREATE INDEX ix_answer_q      ON raw_answer(workspace_id, question_id, run_date DESC);
CREATE INDEX ix_answer_plat   ON raw_answer(workspace_id, platform_code, run_date DESC);
CREATE INDEX ix_answer_mention ON raw_answer(workspace_id, run_date, mention_position);
CREATE INDEX ix_answer_kw     ON raw_answer USING GIN (search_keywords);
CREATE INDEX ix_answer_raw    ON raw_answer USING GIN (raw_response jsonb_path_ops);
-- ★ 回调与轮询可能并发拉取同一子任务，唯一索引兜底防重复入库（重复会让提及率、成本双算）
CREATE UNIQUE INDEX uq_answer_subtask ON raw_answer(provider_subtask_id, run_date);

-- ★★ 信源：合并 referenceList 与 citationList
CREATE TABLE answer_reference (
  id                 BIGINT GENERATED ALWAYS AS IDENTITY,
  workspace_id       BIGINT NOT NULL,
  run_date           DATE   NOT NULL,
  answer_id          BIGINT NOT NULL,
  ref_index          INTEGER,
  title              TEXT,
  url                TEXT NOT NULL,
  url_normalized     TEXT NOT NULL,                -- 去 UTM、统一协议、解短链
  domain             TEXT NOT NULL,
  site               TEXT,
  summary            TEXT,
  publish_time       DATE,
  icon               TEXT,
  is_cited           BOOLEAN NOT NULL DEFAULT FALSE,  -- ★ 是否真被引用
  owner_type         TEXT CHECK (owner_type IN ('own','competitor','third')), -- ★ 三色标记
  matched_article_id BIGINT,                       -- 命中自有文章
  PRIMARY KEY (id, run_date)
) PARTITION BY RANGE (run_date);

CREATE INDEX ix_ref_answer ON answer_reference(answer_id, run_date);
CREATE INDEX ix_ref_url    ON answer_reference(workspace_id, url_normalized);
CREATE INDEX ix_ref_domain ON answer_reference(workspace_id, domain, run_date DESC);
CREATE INDEX ix_ref_article ON answer_reference(matched_article_id, run_date)
  WHERE matched_article_id IS NOT NULL;

-- 全量品牌排名 ← allRankings（竞品自动发现）
CREATE TABLE answer_brand_ranking (
  id            BIGINT GENERATED ALWAYS AS IDENTITY,
  workspace_id  BIGINT NOT NULL,
  run_date      DATE   NOT NULL,
  answer_id     BIGINT NOT NULL,
  brand_name    TEXT NOT NULL,
  rank          INTEGER,
  is_own        BOOLEAN NOT NULL DEFAULT FALSE,
  is_known_competitor BOOLEAN NOT NULL DEFAULT FALSE,
  PRIMARY KEY (id, run_date)
) PARTITION BY RANGE (run_date);
CREATE INDEX ix_ranking_name ON answer_brand_ranking(workspace_id, brand_name, run_date DESC);

-- 关键词级评价 ← keywordEvaluations（负面词 → 内容任务）
CREATE TABLE answer_keyword_eval (
  id            BIGINT GENERATED ALWAYS AS IDENTITY,
  workspace_id  BIGINT NOT NULL,
  run_date      DATE   NOT NULL,
  answer_id     BIGINT NOT NULL,
  keyword       TEXT NOT NULL,
  nature        TEXT CHECK (nature IN ('positive','negative','neutral')),
  context       TEXT,
  PRIMARY KEY (id, run_date)
) PARTITION BY RANGE (run_date);
CREATE INDEX ix_kweval ON answer_keyword_eval(workspace_id, nature, keyword, run_date DESC);

-- 视频引用 ← videoList
CREATE TABLE answer_video (
  id            BIGINT GENERATED ALWAYS AS IDENTITY,
  workspace_id  BIGINT NOT NULL,
  run_date      DATE   NOT NULL,
  answer_id     BIGINT NOT NULL,
  video_platform TEXT, video_id TEXT, title TEXT, url TEXT,
  cover TEXT, author TEXT, duration TEXT, position INTEGER,
  PRIMARY KEY (id, run_date)
) PARTITION BY RANGE (run_date);
```

> `goods`（商品）字段暂留在 `raw_response` JSONB 里，等有电商类客户再抽表。

### ⑤ 成本

```sql
CREATE TABLE cost_record (
  id            BIGINT GENERATED ALWAYS AS IDENTITY,
  workspace_id  BIGINT NOT NULL,
  run_date      DATE   NOT NULL,
  source        TEXT   NOT NULL CHECK (source IN ('geo_api','llm')),
  provider      TEXT,
  platform_code TEXT,
  mode          TEXT,
  model         TEXT,
  ref_type      TEXT,
  ref_id        BIGINT,
  amount        NUMERIC(12,4) NOT NULL,
  input_tokens  INTEGER,
  output_tokens INTEGER,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (id, run_date)
) PARTITION BY RANGE (run_date);
CREATE INDEX ix_cost_ws ON cost_record(workspace_id, run_date DESC, source);

CREATE TABLE daily_cost_summary (
  workspace_id  BIGINT NOT NULL,
  stat_date     DATE   NOT NULL,
  source        TEXT   NOT NULL,
  call_count    INTEGER NOT NULL DEFAULT 0,
  total_amount  NUMERIC(12,4) NOT NULL DEFAULT 0,
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (workspace_id, stat_date, source)
);

CREATE TABLE reconciliation_log (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  stat_date     DATE NOT NULL,
  provider      TEXT NOT NULL,
  local_count   INTEGER, local_amount  NUMERIC(12,4),
  remote_count  INTEGER, remote_amount NUMERIC(12,4),
  diff_rate     NUMERIC(8,4),
  status        TEXT NOT NULL CHECK (status IN ('ok','warn','error')),
  checked_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (stat_date, provider)
);
```

### ⑥ 分析

```sql
-- 四象限诊断
CREATE TABLE diagnosis (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  run_date      DATE   NOT NULL,
  question_id   BIGINT NOT NULL,
  article_id    BIGINT,
  platform_code TEXT,
  quadrant      TEXT NOT NULL CHECK (quadrant IN
                ('ideal','cited_no_brand','found_not_cited','not_found')),
  detail        JSONB,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_diag ON diagnosis(workspace_id, run_date DESC, quadrant);

-- 运营中心的 LLM 归因结果（预生成并缓存，不要用户点开时才算）
CREATE TABLE attribution_analysis (
  id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id      BIGINT NOT NULL,
  run_date          DATE   NOT NULL,
  question_id       BIGINT NOT NULL,
  summary           TEXT,                          -- 规则生成
  competitor_reason TEXT,                          -- LLM + reasoningProcess
  gap_analysis      TEXT,
  suggestions       JSONB,                         -- [{type,text,action,payload}]
  model             TEXT,
  prompt_version    TEXT,
  input_tokens      INTEGER, output_tokens INTEGER,
  cost              NUMERIC(10,4),
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (workspace_id, run_date, question_id)
);

-- 检索词图谱聚合
CREATE TABLE search_keyword_stat (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  stat_date     DATE   NOT NULL,
  platform_code TEXT   NOT NULL,
  keyword       TEXT   NOT NULL,
  occurrence    INTEGER NOT NULL DEFAULT 0,
  has_coverage  BOOLEAN NOT NULL DEFAULT FALSE,    -- 是否已有内容覆盖
  UNIQUE (workspace_id, stat_date, platform_code, keyword)
);
CREATE INDEX ix_skw_gap ON search_keyword_stat(workspace_id, has_coverage, occurrence DESC);

-- 信源平台权重表
CREATE TABLE source_platform_weight (
  id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id    BIGINT NOT NULL,
  stat_month      DATE   NOT NULL,
  platform_code   TEXT   NOT NULL,                 -- AI 平台
  source_domain   TEXT   NOT NULL,                 -- 信源域名
  reference_count INTEGER NOT NULL DEFAULT 0,
  citation_count  INTEGER NOT NULL DEFAULT 0,
  citation_rate   NUMERIC(6,4),
  UNIQUE (workspace_id, stat_month, platform_code, source_domain)
);

-- 人工校正：既沉淀为评测集，也回流到指标（经 answer_effective 视图，见下）
CREATE TABLE correction (
  id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id    BIGINT NOT NULL,
  run_date        DATE   NOT NULL,
  answer_id       BIGINT NOT NULL,
  field           TEXT   NOT NULL                  -- 新增可校正字段时同步修改 answer_effective
                  CHECK (field IN ('mention_position','sentiment')),
  original_value  TEXT,
  corrected_value TEXT,                            -- mention_position 校正为 NULL = 改判为「未提及」
  corrected_by    BIGINT REFERENCES app_user(id),
  note            TEXT,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_correction_answer ON correction(answer_id, run_date, field, created_at DESC);

-- ★ 有效值视图：所有看板、报告、告警的指标一律从这里取，不直接读 raw_answer 的判定列
--   规则：该回答该字段有校正记录 → 取最新一条的校正值（含改判为 NULL）；否则取 API 原值
--   ⚠️ 必须 security_invoker：普通视图以视图 owner 身份执行，会绕过底表 RLS（已实测）
CREATE VIEW answer_effective WITH (security_invoker = true) AS
SELECT ra.id, ra.workspace_id, ra.run_date, ra.brand_id, ra.question_id,
       ra.provider, ra.provider_version, ra.platform_code, ra.mode, ra.region_code,
       CASE WHEN cm.id IS NOT NULL THEN cm.corrected_value::INTEGER
            ELSE ra.mention_position END                      AS mention_position,
       CASE WHEN cs.id IS NOT NULL THEN cs.corrected_value
            ELSE ra.sentiment END                             AS sentiment,
       (cm.id IS NOT NULL OR cs.id IS NOT NULL)               AS is_corrected
FROM raw_answer ra
LEFT JOIN LATERAL (
  SELECT c.id, c.corrected_value FROM correction c
  WHERE c.answer_id = ra.id AND c.run_date = ra.run_date AND c.field = 'mention_position'
  ORDER BY c.created_at DESC, c.id DESC LIMIT 1) cm ON TRUE
LEFT JOIN LATERAL (
  SELECT c.id, c.corrected_value FROM correction c
  WHERE c.answer_id = ra.id AND c.run_date = ra.run_date AND c.field = 'sentiment'
  ORDER BY c.created_at DESC, c.id DESC LIMIT 1) cs ON TRUE;

-- 复盘报告（P2）：LLM 起草 → 人工审阅 → 发布。只有 published 的报告对客户可见
-- （《Prompt 设计规范》§3.8：AI 生成的报告不要直接发客户）
CREATE TABLE report (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id   BIGINT NOT NULL,
  brand_id       BIGINT NOT NULL,
  title          TEXT NOT NULL,
  period_start   DATE NOT NULL,
  period_end     DATE NOT NULL,
  platform_codes TEXT[],
  version        INTEGER NOT NULL DEFAULT 1,
  status         TEXT NOT NULL DEFAULT 'generating' CHECK (status IN
                 ('generating','draft','reviewed','published','failed')),
  content_md     TEXT,                             -- 起草稿 + 人工修改后的正文
  pptx_oss_key   TEXT,
  pdf_oss_key    TEXT,
  model          TEXT,
  prompt_version TEXT,
  job_id         BIGINT,                           -- 关联 async_job.id
  created_by     BIGINT REFERENCES app_user(id),
  reviewed_by    BIGINT REFERENCES app_user(id),
  reviewed_at    TIMESTAMPTZ,
  published_at   TIMESTAMPTZ,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (period_end >= period_start),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX ix_report_ws ON report(workspace_id, period_end DESC);
```

### ⑦ 内容

```sql
CREATE TABLE article (
  id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id       BIGINT NOT NULL,
  brand_id           BIGINT NOT NULL,
  title              TEXT NOT NULL,
  body               TEXT,
  status             TEXT NOT NULL DEFAULT 'draft' CHECK (status IN
                     ('draft','pending_review','approved','rejected',
                      'scheduled','publishing','published','failed')),
  -- 来源上下文（不让用户从空白开始）
  source_type        TEXT CHECK (source_type IN
                     ('operation_suggestion','keyword_gap','negative_keyword','manual')),
  source_ref         JSONB,
  target_question_id BIGINT,
  target_keywords    TEXT[],
  -- 生成溯源
  prompt_version     TEXT,
  model              TEXT,
  -- 自动检测（审核前必须跑完）
  ai_score           NUMERIC(5,2),
  duplicate_rate     NUMERIC(5,2),
  sensitive_hits     TEXT[],
  -- 审核
  created_by         BIGINT REFERENCES app_user(id),
  reviewed_by        BIGINT REFERENCES app_user(id),
  reviewed_at        TIMESTAMPTZ,
  reject_category    TEXT CHECK (reject_category IN
                     ('fact_error','tone_mismatch','structure','ai_flavor','compliance')),
  reject_reason      TEXT,
  created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at         TIMESTAMPTZ,
  CONSTRAINT uq_article_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE,
  FOREIGN KEY (target_question_id, workspace_id) REFERENCES question(id, workspace_id) ON DELETE SET NULL (target_question_id)
);
CREATE INDEX ix_article_status ON article(workspace_id, status, updated_at DESC)
  WHERE deleted_at IS NULL;
CREATE INDEX ix_article_reject ON article(reject_category, reviewed_at DESC)
  WHERE reject_category IS NOT NULL;      -- 打回原因分布 → prompt 迭代

-- 审核留痕（diff 反哺 prompt）
CREATE TABLE article_revision (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  article_id    BIGINT NOT NULL,
  revision_no   INTEGER NOT NULL,
  diff          TEXT,
  edited_by     BIGINT REFERENCES app_user(id),
  note          TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (article_id, revision_no),
  FOREIGN KEY (article_id, workspace_id) REFERENCES article(id, workspace_id) ON DELETE CASCADE
);

-- ★ 发布后自动写入，进入引用追踪
CREATE TABLE article_url (
  id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id        BIGINT NOT NULL,
  article_id          BIGINT,
  brand_id            BIGINT NOT NULL,
  platform_type       TEXT,
  account_id          BIGINT,
  url                 TEXT NOT NULL,
  url_normalized      TEXT NOT NULL,
  title               TEXT,
  published_at        TIMESTAMPTZ,
  -- ★ 收录滞后期四时点
  first_referenced_at TIMESTAMPTZ,
  first_cited_at      TIMESTAMPTZ,
  first_mention_at    TIMESTAMPTZ,
  link_status         TEXT NOT NULL DEFAULT 'ok'
                      CHECK (link_status IN ('ok','dead','redirect')),
  last_checked_at     TIMESTAMPTZ,
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (workspace_id, url_normalized),
  FOREIGN KEY (article_id, workspace_id) REFERENCES article(id, workspace_id) ON DELETE SET NULL (article_id)
);
CREATE INDEX ix_aurl_lookup ON article_url(workspace_id, url_normalized);

CREATE TABLE publish_account (
  id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id        BIGINT NOT NULL,
  brand_id            BIGINT NOT NULL,
  platform_type       TEXT NOT NULL,
  account_name        TEXT NOT NULL,
  credential_ref      TEXT,                        -- 指向密钥存储，不明文存库
  daily_limit         INTEGER NOT NULL DEFAULT 3,  -- 节奏限流
  min_interval_minutes INTEGER NOT NULL DEFAULT 120,
  is_active           BOOLEAN NOT NULL DEFAULT TRUE,
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT uq_publish_account_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

CREATE TABLE publish_plan (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id   BIGINT NOT NULL,
  article_id     BIGINT NOT NULL,
  account_id     BIGINT NOT NULL,
  scheduled_at   TIMESTAMPTZ NOT NULL,
  status         TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN
                 ('scheduled','publishing','published','failed','cancelled')),
  published_url  TEXT,
  attempts       SMALLINT NOT NULL DEFAULT 0,
  last_error     TEXT,
  executed_at    TIMESTAMPTZ,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (article_id, workspace_id) REFERENCES article(id, workspace_id) ON DELETE CASCADE,
  FOREIGN KEY (account_id, workspace_id) REFERENCES publish_account(id, workspace_id)
);
CREATE INDEX ix_plan_due ON publish_plan(status, scheduled_at)
  WHERE status = 'scheduled';
```

### ⑧ 系统

```sql
CREATE TABLE alert_rule (
  id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id    BIGINT,                          -- NULL = 全局规则
  rule_type       TEXT NOT NULL CHECK (rule_type IN
                  ('balance_low','quota_reached','mention_drop','competitor_overtake',
                   'negative_spike','task_failure','pending_timeout','disk',
                   'backup_failed','service_expiring')),   -- 心跳缺失由外部服务告警，不在此列
  threshold       JSONB NOT NULL,
  channels        TEXT[] NOT NULL,                 -- wecom/feishu/email
  recipients      TEXT[],
  silence_minutes INTEGER NOT NULL DEFAULT 60,     -- 静默期，避免轰炸
  is_active       BOOLEAN NOT NULL DEFAULT TRUE,
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE alert_log (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  rule_id        BIGINT REFERENCES alert_rule(id) ON DELETE SET NULL,
  workspace_id   BIGINT,
  level          TEXT NOT NULL                     -- 与《运维手册》§2 告警分级一致
                 CHECK (level IN ('low','medium','high','critical')),
  title          TEXT NOT NULL,
  message        TEXT,
  triggered_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  notified_at    TIMESTAMPTZ,
  channel_result JSONB
);

-- Prompt 版本化
CREATE TABLE prompt_template (
  id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  task_type   TEXT NOT NULL,                       -- attribution/article_gen/expand/classify/...
  version     TEXT NOT NULL,
  content     TEXT NOT NULL,
  is_active   BOOLEAN NOT NULL DEFAULT FALSE,
  ab_weight   SMALLINT NOT NULL DEFAULT 100,       -- A/B 分流权重
  created_by  BIGINT REFERENCES app_user(id),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (task_type, version)
);

-- 任务 → 模型路由（改配置不改代码）
CREATE TABLE llm_route_config (
  id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  task_type         TEXT NOT NULL UNIQUE,
  provider          TEXT NOT NULL,
  model             TEXT NOT NULL,
  fallback_provider TEXT,
  fallback_model    TEXT,
  max_tokens        INTEGER,
  temperature       NUMERIC(3,2),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE llm_call_log (
  id             BIGINT GENERATED ALWAYS AS IDENTITY,
  run_date       DATE NOT NULL,
  workspace_id   BIGINT,
  task_type      TEXT NOT NULL,
  provider       TEXT, model TEXT, prompt_version TEXT,
  input_tokens   INTEGER, output_tokens INTEGER,
  cost           NUMERIC(10,4),
  latency_ms     INTEGER,
  status         TEXT, error TEXT,
  ref_type       TEXT, ref_id BIGINT,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (id, run_date)
) PARTITION BY RANGE (run_date);

CREATE TABLE provider_config (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  provider       TEXT NOT NULL UNIQUE,
  is_active      BOOLEAN NOT NULL DEFAULT FALSE,
  base_url       TEXT,
  token_ref      TEXT,                             -- 指向密钥存储
  capabilities   JSONB,                            -- 能力矩阵
  rate_limit_qps NUMERIC(6,2),
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE system_setting (
  key         TEXT PRIMARY KEY,
  value       JSONB NOT NULL,
  description TEXT,
  updated_by  BIGINT REFERENCES app_user(id),
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 异步任务：《API 接口规范》§11 的 task_id 即 public_id。
-- 状态以本表为准，Celery 不配结果后端（task_ignore_result=True）
CREATE TABLE async_job (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  public_id      UUID NOT NULL UNIQUE DEFAULT gen_random_uuid(),   -- 对外暴露，不暴露自增 id
  workspace_id   BIGINT,                           -- NULL = 系统级任务（如单价实测），仅 owner 可见
  job_type       TEXT NOT NULL CHECK (job_type IN
                 ('article_generate','report_generate','keyword_expand','direction_analyze',
                  'price_measure','export','monitor_run_now','task_retry')),
  status         TEXT NOT NULL DEFAULT 'queued' CHECK (status IN
                 ('queued','running','succeeded','failed','cancelled')),
  progress       NUMERIC(4,3) NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 1),
  params         JSONB,
  result         JSONB,                            -- 只放结果引用（article_id / oss_key 等），不放大块内容
  error          TEXT,
  celery_task_id TEXT,
  heartbeat_at   TIMESTAMPTZ,                      -- 运行中定期刷新；超时未刷新视为 Worker 崩溃
  created_by     BIGINT REFERENCES app_user(id),
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at     TIMESTAMPTZ,
  finished_at    TIMESTAMPTZ
);
CREATE INDEX ix_job_ws ON async_job(workspace_id, created_at DESC);
CREATE INDEX ix_job_active ON async_job(status, heartbeat_at) WHERE status IN ('queued','running');
```

### ⑨ M3 增量（迁移 012）

M3 不新增表，只给已有表补列、补约束（上面 ①–⑧ 的建表语句保持与 002–009 逐字一致，增量统一写在这里）：

```sql
-- 归因结果（E-06）：调用状态与结构化输出。规则摘要不落库，打开运营中心时现算
ALTER TABLE attribution_analysis
  ADD COLUMN status     TEXT NOT NULL DEFAULT 'succeeded'
                        CHECK (status IN ('succeeded','failed','skipped')),
  ADD COLUMN gap_type   TEXT CHECK (gap_type IN
                        ('no_content','weak_content','no_brand_binding','mixed')),
  ADD COLUMN confidence TEXT CHECK (confidence IN ('high','medium','low')),
  ADD COLUMN detail     JSONB,                     -- 完整结构化输出：platform_specific、evidence_refs 等
  ADD COLUMN error      TEXT,
  ADD COLUMN updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  ADD CONSTRAINT fk_attribution_question FOREIGN KEY (question_id, workspace_id)
      REFERENCES question(id, workspace_id) ON DELETE CASCADE;

-- 推荐追问候选池（B-20）：记录出现过的全部平台
ALTER TABLE question_candidate ADD COLUMN platforms TEXT[] NOT NULL DEFAULT '{}';

-- 能力降级（B-04）：本地大模型补算了哪些判定字段，NULL = 全部来自 Provider
ALTER TABLE raw_answer ADD COLUMN llm_filled TEXT[];

-- 路由的模型专属参数，如 Claude 的 effort
ALTER TABLE llm_route_config ADD COLUMN options JSONB;

-- 运营中心「重新生成归因」走异步任务
ALTER TABLE async_job DROP CONSTRAINT async_job_job_type_check;
ALTER TABLE async_job ADD CONSTRAINT async_job_job_type_check CHECK (job_type IN
  ('article_generate','report_generate','keyword_expand','direction_analyze',
   'price_measure','export','monitor_run_now','task_retry','attribution_generate'));

-- 内容任务（一键动作建的 draft 文章）去重：同一建议 / 负面词 / 缺口词只保留一条未完成的任务
CREATE UNIQUE INDEX uq_article_task_key ON article (workspace_id, (source_ref->>'task_key'))
  WHERE deleted_at IS NULL AND status = 'draft' AND source_ref ? 'task_key';
```

迁移 012 同时写入默认数据（不在上面的代码块里，与 011 的种子数据同样处理）：`llm_route_config` 三条默认路由与 `system_setting.llm_prices`（《开发执行方案》§4.1），均 `ON CONFLICT DO NOTHING`，不覆盖线上已改过的配置。

### ⑩ M4 增量（迁移 013）

M4 只新增一张系统级表（备份与恢复演练记录），其余是给已有表补列、补约束、补任务类型：

```sql
-- 知识库（F-01）：URL 来源、抽取出的纯文本（换 embedding 模型时据此重切重嵌）、
-- 内容哈希（同一品牌下同一份资料不重复入库）、处理结果
ALTER TABLE kb_document
  ADD COLUMN url          TEXT,
  ADD COLUMN content      TEXT,
  ADD COLUMN content_hash TEXT,
  ADD COLUMN chunk_count  INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN error        TEXT,
  ADD COLUMN created_by   BIGINT REFERENCES app_user(id),
  ADD COLUMN updated_at   TIMESTAMPTZ NOT NULL DEFAULT now();
CREATE UNIQUE INDEX uq_kb_document_hash ON kb_document (brand_id, content_hash)
  WHERE content_hash IS NOT NULL;

-- 切块的标题路径（检索结果与审核台展示用）与嵌入所用模型：换模型后旧向量不可比，检索只用与当前配置一致的
ALTER TABLE kb_chunk
  ADD COLUMN heading         TEXT,
  ADD COLUMN embedding_model TEXT;

-- 方向分析（F-02）：联网搜索的依据与次数（按次计费）
ALTER TABLE direction_analysis
  ADD COLUMN evidence     JSONB,                    -- [{claim, url}]
  ADD COLUMN search_count INTEGER;

-- 问题的核心词分类（F-03，与 keyword.category 同一套取值）
ALTER TABLE question ADD COLUMN category TEXT CHECK (category IN
  ('brand_core','scene_pain','competitor_compare','category_industry'));

-- 候选池（F-03 / F-04）：语义扩展的结果也进候选池，与推荐追问同一套采纳 / 拒绝；
-- 分类与层级建议（classify）人工确认后才生效
ALTER TABLE question_candidate
  ADD COLUMN origin          TEXT NOT NULL DEFAULT 'recommended'
                             CHECK (origin IN ('recommended','expand')),
  ADD COLUMN keyword_id      BIGINT,
  ADD COLUMN category        TEXT CHECK (category IN
                             ('brand_core','scene_pain','competitor_compare','category_industry')),
  ADD COLUMN tier_suggestion TEXT CHECK (tier_suggestion IN ('core','important','longtail')),
  ADD CONSTRAINT fk_candidate_keyword FOREIGN KEY (keyword_id, workspace_id)
      REFERENCES keyword(id, workspace_id) ON DELETE SET NULL (keyword_id);

-- 文章（F-05 – F-08）：备选标题、目标平台与字数、引用的知识库片段、配图位、审核前自动检测的完整结果
ALTER TABLE article
  ADD COLUMN alt_titles      TEXT[],
  ADD COLUMN target_platform TEXT,                  -- 与 publish_account.platform_type 同一套取值
  ADD COLUMN word_count      INTEGER,               -- 生成时的目标字数
  ADD COLUMN rag_refs        JSONB,                 -- [{chunk_id, document_id, title, heading, score}]
  ADD COLUMN images          JSONB,                 -- [{slot, description, oss_key}]：模型建议配图位，人工上传后填 oss_key
  ADD COLUMN check_report    JSONB,                 -- AI 味逐条问题、查重命中、敏感词、口径检查
  ADD COLUMN checked_hash    TEXT,                  -- 检测时标题 + 正文的哈希；与当前不一致 = 改过稿，须重新检测
  ADD COLUMN checked_at      TIMESTAMPTZ;

-- 修改留痕（F-11）：每次保存存一份快照与按字计的增删量；generated = 模型初稿，edit = 人工修改。
-- 「修改量」是 Prompt A/B 的第二个指标（H-15）
ALTER TABLE article_revision
  ADD COLUMN kind          TEXT NOT NULL DEFAULT 'edit' CHECK (kind IN ('generated','edit')),
  ADD COLUMN snapshot      TEXT,
  ADD COLUMN chars_added   INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN chars_removed INTEGER NOT NULL DEFAULT 0;

-- 发布（F-12 – F-15）：半自动为主（平台适配器 F-17 是 P3）；到期只提醒一次；
-- 同一篇文章在同一账号上只能有一条有效排期
ALTER TABLE publish_plan
  ADD COLUMN mode         TEXT NOT NULL DEFAULT 'manual' CHECK (mode IN ('manual','api')),
  ADD COLUMN reminded_at  TIMESTAMPTZ,
  ADD COLUMN created_by   BIGINT REFERENCES app_user(id),
  ADD COLUMN published_by BIGINT REFERENCES app_user(id);
CREATE UNIQUE INDEX uq_plan_article_account ON publish_plan (article_id, account_id)
  WHERE status IN ('scheduled','publishing','published');
CREATE INDEX ix_plan_account ON publish_plan (account_id, scheduled_at)
  WHERE status IN ('scheduled','publishing','published');

-- 知识库入库、文章自动检测、候选问题分类走异步任务
ALTER TABLE async_job DROP CONSTRAINT async_job_job_type_check;
ALTER TABLE async_job ADD CONSTRAINT async_job_job_type_check CHECK (job_type IN
  ('article_generate','report_generate','keyword_expand','direction_analyze',
   'price_measure','export','monitor_run_now','task_retry','attribution_generate',
   'kb_ingest','article_check','question_classify'));

-- Prompt 版本可绑定模型（H-13 – H-15）：同一份 prompt 的两个版本各绑一个模型、按 ab_weight 分流，
-- 就能比较模型的打回率与修改量。为空则按 llm_route_config 路由；绑定的模型失败照常切路由里的备用模型
ALTER TABLE prompt_template
  ADD COLUMN provider TEXT,
  ADD COLUMN model    TEXT,
  ADD COLUMN note     TEXT,                         -- 这一版改了什么
  ADD CONSTRAINT ck_prompt_model CHECK ((provider IS NULL) = (model IS NULL));

-- 备份与恢复演练记录（H-17）：备份脚本跑完写一条（成功或失败），恢复演练由 owner 在管理端登记。
-- 系统级表，不带 workspace_id，只有 /api/system 能访问
CREATE TABLE backup_record (
  id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind        TEXT NOT NULL CHECK (kind IN ('backup','restore_drill')),
  status      TEXT NOT NULL CHECK (status IN ('succeeded','failed')),
  started_at  TIMESTAMPTZ,
  finished_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  file_name   TEXT,                                -- 备份：生成的文件；演练：用的哪一份备份
  size_bytes  BIGINT,
  detail      JSONB,                               -- 演练：行数核对、权限自检结果、耗时
  note        TEXT,
  created_by  BIGINT REFERENCES app_user(id),      -- 脚本写入为 NULL
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_backup_record ON backup_record (kind, finished_at DESC);
```

迁移 013 同时写入默认数据（不在上面的代码块里，与 012 同样处理）：`llm_route_config` 五条默认路由（`article_gen` / `ai_detect` / `expand` / `classify` / `direction`，《开发执行方案》§4.1），`system_setting.llm_prices` 补联网搜索的按次单价与 embedding 单价，均不覆盖线上已改过的配置。

**几处取舍**：

- **语义扩展的结果进候选池，不直接进问题表**。问题表里的问题默认参与监测（花钱），扩出来的问题要人工勾选才转正，这与推荐追问回流（B-20）是同一件事，复用 `question_candidate` 的采纳 / 拒绝，`origin` 区分来源
- **文章的检测结果整份存 `check_report`**，`ai_score` / `duplicate_rate` / `sensitive_hits` 仍是列表页与排序用的摘要列。`checked_hash` 保证「审核前必须跑完」：改过稿就得重新检测才能提交审核
- **修改留痕存快照**：只存 diff 无法还原「模型初稿 vs 终稿」，而这是判断 prompt 好坏的直接证据；单篇文章几千字、几次修改，快照的体量可以忽略
- **排期的唯一约束只管有效状态**：取消或失败的排期可以在同一账号重新排；同一篇文章可以排到多个账号（知乎、公众号各发一次），每个账号一条有效排期
- **到期提醒只用 `reminded_at` 一列**（M4 第 5 批细化 SQL 注释里的「只提醒一次」）：到点推一次；过点 24 小时还没回填、且上次提醒早于这个时点的再推一次；之后不再推，留在总览待办里直到回填或取消
- **模型 A/B 借 prompt 版本做**：路由是按任务的一对一配置，给 `prompt_template` 加可选的 `provider` / `model`，两个版本绑不同模型、按 `ab_weight` 分流，就不用为 A/B 另建一套路由

### ⑪ M4 增量（迁移 014）

审核（M4 第 4 批）补一张审核记录表。新建的租户表**不会**被 010 的 RLS 循环覆盖（那是按迁移当时已有的表发现的），在本迁移里显式开启；`tests/integration/test_tenant_isolation.py` 校验每张带 `workspace_id` 的表都已强制 RLS：

```sql
-- 审核记录（F-10 / F-11 / H-15）：每次通过或打回各记一条。文章上的 reject_category 只留最近一次，
-- 打回率与打回原因分布要按每次决定算（同一篇被打回两次算两次）；prompt 版本与模型照抄自文章，事后改了也能追溯
CREATE TABLE article_review (
  id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id    BIGINT NOT NULL,
  article_id      BIGINT NOT NULL,
  decision        TEXT NOT NULL CHECK (decision IN ('approved','rejected')),
  reject_category TEXT CHECK (reject_category IN
                  ('fact_error','tone_mismatch','structure','ai_flavor','compliance')),
  reject_reason   TEXT,
  prompt_version  TEXT,
  model           TEXT,
  chars_changed   INTEGER NOT NULL DEFAULT 0,   -- 决定时，模型初稿之后累计的人工增删字数（修改量）
  reviewed_by     BIGINT REFERENCES app_user(id),
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK ((decision = 'rejected') = (reject_category IS NOT NULL)),
  FOREIGN KEY (article_id, workspace_id) REFERENCES article(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX ix_article_review ON article_review (workspace_id, created_at DESC);

-- 010 的 RLS 是按当时已有的表自动发现的，之后新建的租户表要自己开（写法与 §5 一致）
ALTER TABLE article_review ENABLE ROW LEVEL SECURITY;
ALTER TABLE article_review FORCE ROW LEVEL SECURITY;
CREATE POLICY ws_isolation ON article_review
  USING (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  )
  WITH CHECK (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  );
```

### ⑫ M5 增量（迁移 015）

M5 新增一张租户表（客户交付设置），其余是给已有表补约束、补列。新表在本迁移里显式开启并强制 RLS（理由同 ⑪）：

```sql
-- 账号分列（H-05）：owner 是全局角色、其余角色必须绑定客户（应用层早已这样校验，这里落成约束）；
-- 客户账号只读单个客户，一个客户账号只能绑一个客户
ALTER TABLE user_workspace_role
  ADD CONSTRAINT ck_uwr_scope CHECK ((role = 'owner') = (workspace_id IS NULL));
CREATE UNIQUE INDEX uq_uwr_client ON user_workspace_role (user_id) WHERE role = 'client';
ALTER TABLE invitation
  ADD COLUMN revoked_at TIMESTAMPTZ,                -- 撤销的邀请链接立即失效
  ADD CONSTRAINT ck_invitation_scope CHECK ((role = 'owner') = (workspace_id IS NULL));

-- 告警推送失败重推（M5 告警链路）：high / critical 级全部渠道都失败的，由 retry-alerts 重推，最多 3 次
ALTER TABLE alert_log ADD COLUMN push_attempts SMALLINT NOT NULL DEFAULT 1;

-- 复盘报告（G-01 / G-02）：起草时把用到的数字整份存进快照，预览、PPT 与数字校验都只读快照——
-- 已发布的报告不随后续人工校正变动（《技术方案》§9）。重新起草 = 同一品牌同一周期的新版本
ALTER TABLE report
  ADD COLUMN origin        TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual','scheduled')),
  ADD COLUMN data_snapshot JSONB,                   -- 指标、按平台拆分、竞品、本期动作、效果、下期计划素材
  ADD COLUMN data_as_of    TIMESTAMPTZ,             -- 数据截取时间，报告上注明
  ADD COLUMN draft_md      TEXT,                    -- 模型初稿；content_md 是人工改过的终稿
  ADD COLUMN error         TEXT,
  ADD COLUMN pushed_at     TIMESTAMPTZ,
  ADD COLUMN push_result   JSONB;                   -- 推送给客户的各渠道结果（G-06）
CREATE UNIQUE INDEX uq_report_version ON report (brand_id, period_start, period_end, version);

-- 客户交付设置（G-06 / G-07）：白标、报告周期、客户侧推送渠道。每个客户最多一行，没有行 = 全部默认。
-- webhook 地址本身就是凭据（拿到就能往客户群里发消息）：应用层加密后存，接口只返回「已配置」，不回显
CREATE TABLE delivery_setting (
  workspace_id       BIGINT PRIMARY KEY REFERENCES workspace(id) ON DELETE CASCADE,
  display_name       TEXT,                          -- 交付品牌名，覆盖全局（system_setting.delivery_brand）
  logo_oss_key       TEXT,                          -- 交付品牌 logo，覆盖全局
  report_cycle       TEXT NOT NULL DEFAULT 'off' CHECK (report_cycle IN ('off','weekly','monthly')),
  wecom_webhook_enc  TEXT,
  feishu_webhook_enc TEXT,
  feishu_secret_enc  TEXT,                          -- 飞书机器人开了签名校验时的密钥
  push_emails        TEXT[],
  updated_by         BIGINT REFERENCES app_user(id),
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE delivery_setting ENABLE ROW LEVEL SECURITY;
ALTER TABLE delivery_setting FORCE ROW LEVEL SECURITY;
CREATE POLICY ws_isolation ON delivery_setting
  USING (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  )
  WITH CHECK (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  );
```

迁移 015 同时写入默认数据（不在上面的代码块里，与 012、013 同样处理）：`llm_route_config` 的 `report` 默认路由（《开发执行方案》§4.1），`system_setting.export_limits` 默认导出限额（operator 50、客户 20，每个业务日），均不覆盖线上已改过的配置。全局交付品牌（`system_setting.delivery_brand`：名称与 logo）不写默认值，未设置时客户端与报告显示中性的标题。

**几处取舍**：

- **约束落到数据库**：「owner 是全局角色、其余角色必须绑定客户」应用层从 M0 起就这样校验，这里补成 CHECK；「一个客户账号只绑一个客户」用部分唯一索引兜底。「客户账号不能拿内部角色」跨两张表（`app_user.user_type` 与 `user_workspace_role.role`），用触发器代价大于收益，留在应用层校验（邀请与接受时各校验一次，有测试）
- **报告存数据快照**：已发布的报告不随后续人工校正变动（《技术方案》§9），而 `answer_effective` 视图是实时的，所以起草时把用到的数字整份存进 `data_snapshot`，预览、PPT、数字校验都只读快照。模型初稿另存 `draft_md`，与终稿对比就是审阅人的修改量
- **重新起草 = 新版本**：同一品牌同一周期再起草一次是新的一行（`version` 顺延），旧版本留着可对比；`uq_report_version` 防并发重复
- **客户推送渠道按客户存、加密存**：客户的群机器人地址各不相同，不能放 `.env`；地址本身就是凭据，应用层加密（与 MFA 密钥同一套机制），接口只返回「已配置」、不回显。我们自己的告警渠道仍在 `.env`
- **告警重推只记次数**：哪个渠道失败已在 `channel_result` 里，重推只需要知道推过几次（最多 3 次）。只要有一个渠道成功就算送达，不再重推

### ⑬ M6 增量（迁移 016）

M6（数据生命周期与合规，H-04、H-20）新增一张租户表（导出记录），其余是给客户表补列、给三个类型约束补取值。新表在本迁移里显式开启并强制 RLS（理由同 ⑪）：

```sql
-- 数据保留期（H-04）：进入「已终止」的时间，保留期截止日 = 这一刻的北京日期 + data_retain_days。
-- 数据删除（H-20）完成的时间：客户行本身留作合同记录（名称、套餐、服务期、服务费），状态为 archived
ALTER TABLE workspace
  ADD COLUMN terminated_at   TIMESTAMPTZ,
  ADD COLUMN data_deleted_at TIMESTAMPTZ;

-- 客户数据导出（H-20）：owner 发起，后台打成 ZIP 存进对象存储，7 天内可下载；过期删文件、留记录
CREATE TABLE workspace_export (
  id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id        BIGINT NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  status              TEXT NOT NULL DEFAULT 'queued'
                      CHECK (status IN ('queued','running','succeeded','failed','expired')),
  include_screenshots BOOLEAN NOT NULL DEFAULT FALSE,
  oss_key             TEXT,
  size_bytes          BIGINT,
  sha256              TEXT,
  summary             JSONB,                       -- 各文件的行数与截图数，说明文件里同样列出
  error               TEXT,
  job_id              BIGINT,                      -- 关联 async_job.id
  expires_at          TIMESTAMPTZ,                 -- 成功后 7 天；过期删文件、状态改 expired
  download_count      INTEGER NOT NULL DEFAULT 0,
  last_downloaded_at  TIMESTAMPTZ,
  created_by          BIGINT REFERENCES app_user(id),
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at         TIMESTAMPTZ
);
CREATE INDEX ix_workspace_export ON workspace_export (workspace_id, created_at DESC);

ALTER TABLE workspace_export ENABLE ROW LEVEL SECURITY;
ALTER TABLE workspace_export FORCE ROW LEVEL SECURITY;
CREATE POLICY ws_isolation ON workspace_export
  USING (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  )
  WITH CHECK (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  );

-- 客户数据删除（H-20）走异步任务。删除任务是系统级任务（workspace_id 为 NULL，客户 id 在 params 里）——
-- 挂在客户名下的话，它删该客户的任务记录时会把自己也删掉
ALTER TABLE async_job DROP CONSTRAINT async_job_job_type_check;
ALTER TABLE async_job ADD CONSTRAINT async_job_job_type_check CHECK (job_type IN
  ('article_generate','report_generate','keyword_expand','direction_analyze',
   'price_measure','export','monitor_run_now','task_retry','attribution_generate',
   'kb_ingest','article_check','question_classify','workspace_purge'));

-- 保留期提醒（H-04）：截止前 N 天各一次，截止当天起每天一次
ALTER TABLE alert_rule DROP CONSTRAINT alert_rule_rule_type_check;
ALTER TABLE alert_rule ADD CONSTRAINT alert_rule_rule_type_check CHECK (rule_type IN
  ('balance_low','quota_reached','mention_drop','competitor_overtake',
   'negative_spike','task_failure','pending_timeout','disk',
   'backup_failed','service_expiring','data_retention'));

-- 旧分区归档（H-04）：导出、校验通过后登记一条，与备份、恢复演练同一张记录表
ALTER TABLE backup_record DROP CONSTRAINT backup_record_kind_check;
ALTER TABLE backup_record ADD CONSTRAINT backup_record_kind_check
  CHECK (kind IN ('backup','restore_drill','partition_archive'));
```

迁移 016 同时写入数据（不在上面的代码块里，与 012、013、015 同样处理）：迁移前就已是「已终止 / 已归档」的客户，用 `updated_at` 回填 `terminated_at`（近似值，只影响提醒日期）；默认全局告警规则 `data_retention`（`{"days": [14, 7, 1]}`、企业微信、静默 1 天），已有同类型全局规则时不写。

**几处取舍**：

- **终止时间单独记**：截止日要从「哪天终止的」算起，`updated_at` 改任何字段都会刷新，不能用；状态改为「已终止」时由状态接口写入，之后不再变（已终止只能走向已归档）
- **客户行不删**：删除的是客户的业务数据，客户行留作合同记录——成本中心的历史月份、审计日志里的 `workspace_id` 都还指向它；联系人与备注清空，`data_deleted_at` 标明数据已删。「已归档」= 数据已删除，只能由删除任务在零残留扫描通过后写入（《开发执行方案》§6 M6）
- **导出记录单独一张表**：导出包的生命周期（7 天后删文件、下载次数）比异步任务长，异步任务只管「正在打包」；删除客户时记录随该客户的数据一起删
- **删除任务挂在系统名下**：删除会清掉该客户的全部异步任务记录，任务本身要留下作为执行记录（参数、各表删除行数、扫描结果），所以 `workspace_id` 为空；只有 owner 能看
- **分区归档复用备份记录表**：分区归档和备份一样是「导出了一个文件、校验过、要能查到」，加一个类型比另建一张表简单，「备份与分区」页同一处查看

---

### ⑭ M7 增量（迁移 017）

M7 第 5 批按 15 个客户 × 12 个月的数据量压测（《开发执行方案》§6 M7）发现两件与表结构无关、但决定查询快慢的事：

1. **RLS 的策略是 OR**（「owner 或本客户」，§5），规划器用不上 `workspace_id` 开头的索引——查询里没有显式写客户条件时，会扫时间窗内**全部客户**的分区，客户越多越慢。按品牌查回答是最常见的形状，给它一个不依赖客户条件的索引；子表的聚合改为逐行关联（代码侧，见《开发执行方案》M7 踩坑）
2. **通用计划**：驱动（psycopg 3）把同一条语句执行到第 5 次后改用服务端预备语句，PostgreSQL 随后可能换成不看参数值的通用计划——日期参数未知，分区裁不掉，行数靠猜。分区表的查询依赖规划时知道日期，应用角色一律按实际参数规划（多花几毫秒规划时间）

```sql
-- 按品牌查回答（看板、趋势、问答明细、最近一次检测日期……）走它：RLS 的 OR 策略用不上 workspace_id 开头的索引，
-- 只靠 RLS 的查询会扫时间窗内全部客户的分区（M7 第 5 批压测：15 个客户时「最近检测日期」每个品牌 130 ms）
CREATE INDEX ix_answer_brand ON raw_answer (brand_id, run_date DESC);

-- 应用角色每次都按实际参数规划：驱动把重复执行的语句转成服务端预备语句后，PostgreSQL 可能换成不看参数值的通用计划，
-- 分区裁不掉、行数靠猜（压测：同一个接口第 6 次起从 0.6 秒变成 16 秒）
ALTER ROLE geo_app SET plan_cache_mode = 'force_custom_plan';
```

> 在分区父表上建索引会给每个分区各建一个，建的过程中挡写入（分区父表不支持 `CONCURRENTLY`）。上线时约 90 万行（一年的量）只要一两秒，部署脚本拿着计划任务的锁、Worker 在重启，没有写入；以后新建的分区自动带上。`ALTER ROLE … SET` 对新连接生效，部署时 API 与 Worker 会重启。

## 5. 行级安全（RLS）

```sql
-- 对每张带 workspace_id 的表执行
ALTER TABLE brand ENABLE ROW LEVEL SECURITY;
ALTER TABLE brand FORCE ROW LEVEL SECURITY;       -- 连表 owner 也拦

CREATE POLICY ws_isolation ON brand
  USING (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  )
  WITH CHECK (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  );
```

**`workspace` 表本身**没有 `workspace_id` 列（它的 `id` 就是租户键），按列自动发现时会被漏掉，必须单独加策略，否则任何会话都能读到全部客户的名称和套餐：

```sql
ALTER TABLE workspace ENABLE ROW LEVEL SECURITY;
ALTER TABLE workspace FORCE ROW LEVEL SECURITY;
CREATE POLICY ws_isolation ON workspace
  USING (
    current_setting('app.is_owner', true) = 'on'
    OR id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  )
  WITH CHECK (current_setting('app.is_owner', true) = 'on');
```

（非 owner 上下文只能读到自己这一个客户，且不能新建或改动客户记录。）

应用侧每次取连接后设置：

```sql
SET LOCAL app.workspace_id = '12';
SET LOCAL app.is_owner = 'off';
```

**四个要点**：

1. **必须 `FORCE ROW LEVEL SECURITY`** —— 否则表 owner 角色会绕过策略
2. **必须用非 owner 的 `geo_app` 角色连接**
3. `SET LOCAL` 只在事务内有效，**每个事务开头都要设**——放进 SQLAlchemy 的连接事件里统一处理，不要靠人记
4. **视图一律 `WITH (security_invoker = true)`** —— 普通视图以视图 owner（迁移角色）身份读底表，RLS 失效，已实测会把其他客户的行读出来

> RLS 是第二道防线。第一道仍是应用层的 `get_scoped_session(workspace_id)`，第三道是自动化越权测试。

### 5.1 权限自检（迁移后 + 每次部署前）

以下四条查询**期望全部返回 0 行 / `f`**，任一不符即阻断部署。放进越权测试脚本的前置步骤（A-10），用迁移角色执行：

```sql
-- ① 普通表 / 分区父表：geo_app 缺少访问权限的（漏授权 → 应用报 permission denied）
SELECT c.relname
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r','p') AND NOT c.relispartition
  AND c.relname <> 'alembic_version'
  AND NOT has_table_privilege('geo_app', c.oid, 'SELECT');

-- ② 分区子表：geo_app 仍持有任何权限的（可绕过 RLS / 删审计日志）
SELECT c.relname
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r','p') AND c.relispartition
  AND has_table_privilege('geo_app', c.oid, 'SELECT,INSERT,UPDATE,DELETE');

-- ③ 审计日志父表：期望两列都是 f
SELECT has_table_privilege('geo_app', 'audit_log', 'UPDATE') AS can_update,
       has_table_privilege('geo_app', 'audit_log', 'DELETE') AS can_delete;

-- ④ 租户表之间的外键没带 workspace_id 的（可跨客户引用，见 §3.4）
--    alert_log → alert_rule 例外：全局规则 workspace_id 为 NULL，且两表仅 owner 可访问
SELECT con.conrelid::regclass AS child_table, con.conname
FROM pg_constraint con
WHERE con.contype = 'f' AND con.conparentid = 0
  AND con.connamespace = 'public'::regnamespace
  AND con.confrelid <> 'workspace'::regclass
  AND con.conrelid <> 'alert_log'::regclass
  AND EXISTS (SELECT 1 FROM pg_attribute a
              WHERE a.attrelid = con.confrelid AND a.attname = 'workspace_id')
  AND NOT EXISTS (SELECT 1 FROM pg_attribute a
                  WHERE a.attrelid = con.conrelid AND a.attnum = ANY (con.conkey)
                    AND a.attname = 'workspace_id');
```

---

## 6. 分区管理

```sql
-- 建分区（run_date 与 log_month 两类）
CREATE OR REPLACE FUNCTION create_monthly_partitions(target_month DATE)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  t TEXT;
  p TEXT;
  start_d DATE := date_trunc('month', target_month)::DATE;
  end_d   DATE := (date_trunc('month', target_month) + INTERVAL '1 month')::DATE;
  suffix  TEXT := to_char(start_d, 'YYYYMM');
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'raw_answer','answer_reference','answer_brand_ranking',
    'answer_keyword_eval','answer_video','cost_record','llm_call_log','audit_log'
  ] LOOP
    p := t || '_' || suffix;
    EXECUTE format(
      'CREATE TABLE IF NOT EXISTS %I PARTITION OF %I FOR VALUES FROM (%L) TO (%L)',
      p, t, start_d, end_d);
    -- ★ 子分区不给 geo_app 任何权限：只能经父表访问，RLS 与审计 append-only 才生效（见 §1）
    --   对已存在的分区重复执行也安全，可用于补救
    EXECUTE format('REVOKE ALL ON %I FROM geo_app', p);
  END LOOP;
END $$;

-- 初始化：本月 + 未来 3 个月
-- ⚠️ 必须加 ::DATE —— DATE + INTERVAL 的结果是 timestamp，不加会报
--    function create_monthly_partitions(timestamp without time zone) does not exist（已实测）
SELECT create_monthly_partitions(CURRENT_DATE);
SELECT create_monthly_partitions((CURRENT_DATE + INTERVAL '1 month')::DATE);
SELECT create_monthly_partitions((CURRENT_DATE + INTERVAL '2 month')::DATE);
SELECT create_monthly_partitions((CURRENT_DATE + INTERVAL '3 month')::DATE);
```

> 函数会遍历 8 张分区父表，它们分布在 002 / 005 / 006 / 009 四个迁移里，所以**函数与初始分区放在 010**（全部父表建完之后），不能放在 005——放在 005 会因 `cost_record`、`llm_call_log` 尚不存在而失败（已实测）。

**宝塔计划任务每月 25 日**调用一次，提前建下月分区。**必须用迁移角色执行**（建分区要求是父表 owner，geo_app 没有这个权限，也不应该有）。

> ⚠️ **忘记建分区 = 当天所有写入失败**。这个任务的失败告警级别设为 critical。
>
> ⚠️ **任何时候都只用 `create_monthly_partitions()` 建分区**，不要手写 `CREATE TABLE ... PARTITION OF`——手写会漏掉权限收回，等于给 geo_app 开了绕过 RLS 的口子。

**归档**（12 个月以上，M6）：`python -m app.cli archive-partitions` 每月一次，把七张事实表的旧分区按客户导出成 JSON 行文件（`to_jsonb`，恢复用 `jsonb_populate_record`）存进对象存储、读回校验后登记在 `backup_record`（`kind = partition_archive`），再打印删除 SQL 由人用迁移角色执行。按客户拆文件，删除客户数据时它的归档一起删掉。审计日志不归档。步骤与恢复见《运维手册》§5.3：

```sql
ALTER TABLE raw_answer DETACH PARTITION raw_answer_202509;
DROP TABLE raw_answer_202509;
-- 其余六张表同样处理，七张表在一个事务里（archive-partitions 打印完整的 SQL）
```

---

## 7. 关键查询模式

**四象限诊断**（零 LLM 成本，纯 SQL）：

```sql
SELECT
  au.article_id,
  CASE
    WHEN ar.is_cited AND ra.mention_position IS NOT NULL THEN 'ideal'
    WHEN ar.is_cited AND ra.mention_position IS NULL     THEN 'cited_no_brand'
    WHEN ar.id IS NOT NULL AND NOT ar.is_cited           THEN 'found_not_cited'
    ELSE 'not_found'
  END AS quadrant
FROM article_url au
LEFT JOIN answer_reference ar
       ON ar.workspace_id = au.workspace_id
      AND ar.url_normalized = au.url_normalized
      AND ar.run_date BETWEEN :d1 AND :d2
LEFT JOIN raw_answer ra
       ON ra.id = ar.answer_id AND ra.run_date = ar.run_date
WHERE au.workspace_id = :ws;
```

**检索词缺口**：

```sql
SELECT keyword, SUM(occurrence) AS n
FROM search_keyword_stat
WHERE workspace_id = :ws AND stat_date >= :since AND NOT has_coverage
GROUP BY keyword ORDER BY n DESC LIMIT 50;
```

**待轮询任务**（跨境部署的主路径）：

```sql
SELECT * FROM provider_task
WHERE status IN ('submitted','processing')
  AND (last_polled_at IS NULL OR last_polled_at < now() - INTERVAL '3 minutes')
  AND timeout_at > now()
ORDER BY submitted_at LIMIT 200;
```

---

## 8. 迁移顺序

| # | 迁移 | 内容 |
|---|---|---|
| 001 | extensions_and_role | vector / citext / pg_trgm，`geo_app` 角色 + **默认权限**（§1） |
| 002 | tenant_and_auth | ① 域 + audit_log 分区 |
| 003 | brand_and_knowledge | ② 域 |
| 004 | question_and_keyword | ③ 域 |
| 005 | monitor_core | ④ 域（`raw_answer` 等分区父表在此一次建对） |
| 006 | cost | ⑤ 域 |
| 007 | analysis | ⑥ 域 |
| 008 | content | ⑦ 域 |
| 009 | system | ⑧ 域 |
| 010 | partitions_and_rls | **分区函数 + 初始分区**（§6，须在全部分区父表建完后）；所有租户表的 RLS；结束前跑 §5.1 权限自检，不通过则迁移失败 |
| 011 | seed_dict | 平台字典、默认告警规则（初始 prompt 改由 `python -m app.cli sync-prompts` 从 `app/prompts/` 导入） |
| 012 | m3_analysis_llm | §4 ⑨：归因结果列、候选池来源平台、`raw_answer.llm_filled`、路由参数、异步任务类型、内容任务去重索引；默认路由与 LLM 单价 |
| 013 | m4_content_loop | §4 ⑩：知识库与切块补列、方向分析依据、问题分类、候选池接入语义扩展、文章生成与检测列、修改快照、排期补列与唯一约束、prompt 版本绑定模型、异步任务类型、`backup_record`；M4 默认路由与联网搜索 / embedding 单价 |
| 014 | m4_review | §4 ⑪：审核记录表（每次通过 / 打回一条，打回率与修改量按它统计）及其 RLS |
| 015 | m5_delivery | §4 ⑫：账号分列约束、邀请可撤销、告警推送次数、报告数据快照与版本唯一、客户交付设置表及其 RLS；`report` 默认路由与导出限额 |
| 016 | m6_data_lifecycle | §4 ⑬：客户的终止时间与数据删除时间、导出记录表及其 RLS、删除任务类型、`data_retention` 告警类型、分区归档的登记类型；回填终止时间、默认保留期提醒规则 |
| 017 | m7_query_plans | §4 ⑭：按品牌查回答的索引；应用角色总是按实际参数规划（`plan_cache_mode`） |

> **分区表必须在 005 一次建对**（`PARTITION BY` 不能后加），这是整套迁移里唯一不可逆的决定。
>
> **全部迁移用同一个迁移角色执行**（当前即 `postgres`），否则 §1 的默认权限对后建的表不生效。

---

## 9. 容量校验

5 客户、方案 A（4,740 次/客户/月）：

| 表 | 月行数 | 月体积（含索引） |
|---|---|---|
| `raw_answer` | 23,700 | ~0.5 GB |
| `answer_reference` | ~355,000 | ~0.15 GB |
| `answer_brand_ranking` | ~120,000 | ~0.02 GB |
| `answer_keyword_eval` | ~70,000 | ~0.02 GB |
| 其余 | — | ~0.01 GB |
| **合计** | | **≈ 0.7 GB/月 → 8.4 GB/年** |

可用 75GB → **约 9 年**。磁盘不是约束。

---

*2026-09-09 · 配套《技术方案》《开发执行方案》《管理端功能设计》*