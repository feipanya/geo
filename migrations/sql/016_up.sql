-- 源自《数据库设计》§4 ⑬，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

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

-- 迁移前就已是「已终止 / 已归档」的客户：用 updated_at 回填终止时间（近似值，只影响保留期提醒的日期）
UPDATE workspace SET terminated_at = updated_at
 WHERE status IN ('terminated', 'archived') AND terminated_at IS NULL;

-- 默认全局告警规则（《开发执行方案》§6 M6 口径 4）：已有同类型全局规则时不写
INSERT INTO alert_rule (workspace_id, rule_type, threshold, channels, silence_minutes)
SELECT NULL, 'data_retention', '{"days": [14, 7, 1]}', ARRAY['wecom'], 1440
 WHERE NOT EXISTS (SELECT 1 FROM alert_rule WHERE workspace_id IS NULL AND rule_type = 'data_retention');
