-- 源自《数据库设计》§4 ④，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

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
