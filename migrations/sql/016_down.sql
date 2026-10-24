DELETE FROM alert_rule WHERE rule_type = 'data_retention';
ALTER TABLE alert_rule DROP CONSTRAINT alert_rule_rule_type_check;
ALTER TABLE alert_rule ADD CONSTRAINT alert_rule_rule_type_check CHECK (rule_type IN
  ('balance_low','quota_reached','mention_drop','competitor_overtake',
   'negative_spike','task_failure','pending_timeout','disk',
   'backup_failed','service_expiring'));
DELETE FROM backup_record WHERE kind = 'partition_archive';
ALTER TABLE backup_record DROP CONSTRAINT backup_record_kind_check;
ALTER TABLE backup_record ADD CONSTRAINT backup_record_kind_check CHECK (kind IN ('backup','restore_drill'));
DELETE FROM async_job WHERE job_type = 'workspace_purge';
ALTER TABLE async_job DROP CONSTRAINT async_job_job_type_check;
ALTER TABLE async_job ADD CONSTRAINT async_job_job_type_check CHECK (job_type IN
  ('article_generate','report_generate','keyword_expand','direction_analyze',
   'price_measure','export','monitor_run_now','task_retry','attribution_generate',
   'kb_ingest','article_check','question_classify'));
DROP TABLE workspace_export;
ALTER TABLE workspace DROP COLUMN terminated_at, DROP COLUMN data_deleted_at;
