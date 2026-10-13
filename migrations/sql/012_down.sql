DELETE FROM system_setting WHERE key = 'llm_prices';
DELETE FROM llm_route_config WHERE task_type IN ('attribution', 'suggestion', 'answer_fill');
DROP INDEX IF EXISTS uq_article_task_key;
DELETE FROM async_job WHERE job_type = 'attribution_generate';
ALTER TABLE async_job DROP CONSTRAINT async_job_job_type_check;
ALTER TABLE async_job ADD CONSTRAINT async_job_job_type_check CHECK (job_type IN
  ('article_generate','report_generate','keyword_expand','direction_analyze',
   'price_measure','export','monitor_run_now','task_retry'));
ALTER TABLE llm_route_config DROP COLUMN options;
ALTER TABLE raw_answer DROP COLUMN llm_filled;
ALTER TABLE question_candidate DROP COLUMN platforms;
ALTER TABLE attribution_analysis
  DROP CONSTRAINT fk_attribution_question,
  DROP COLUMN status, DROP COLUMN gap_type, DROP COLUMN confidence,
  DROP COLUMN detail, DROP COLUMN error, DROP COLUMN updated_at;
