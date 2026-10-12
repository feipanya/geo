-- 源自《数据库设计》§4 ⑧，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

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
