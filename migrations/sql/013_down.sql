UPDATE system_setting
   SET value = (value #- '{tools,anthropic/web_search}') #- '{models,bailian/text-embedding-v3}'
 WHERE key = 'llm_prices';
UPDATE system_setting SET value = value - 'tools'
 WHERE key = 'llm_prices' AND value->'tools' = '{}'::jsonb;
DELETE FROM llm_route_config WHERE task_type IN ('article_gen', 'ai_detect', 'expand', 'classify', 'direction');
DROP TABLE backup_record;
ALTER TABLE prompt_template
  DROP CONSTRAINT ck_prompt_model, DROP COLUMN provider, DROP COLUMN model, DROP COLUMN note;
DELETE FROM async_job WHERE job_type IN ('kb_ingest', 'article_check', 'question_classify');
ALTER TABLE async_job DROP CONSTRAINT async_job_job_type_check;
ALTER TABLE async_job ADD CONSTRAINT async_job_job_type_check CHECK (job_type IN
  ('article_generate','report_generate','keyword_expand','direction_analyze',
   'price_measure','export','monitor_run_now','task_retry','attribution_generate'));
DROP INDEX IF EXISTS ix_plan_account;
DROP INDEX IF EXISTS uq_plan_article_account;
ALTER TABLE publish_plan
  DROP COLUMN mode, DROP COLUMN reminded_at, DROP COLUMN created_by, DROP COLUMN published_by;
ALTER TABLE article_revision
  DROP COLUMN kind, DROP COLUMN snapshot, DROP COLUMN chars_added, DROP COLUMN chars_removed;
ALTER TABLE article
  DROP COLUMN alt_titles, DROP COLUMN target_platform, DROP COLUMN word_count, DROP COLUMN rag_refs,
  DROP COLUMN images, DROP COLUMN check_report, DROP COLUMN checked_hash, DROP COLUMN checked_at;
ALTER TABLE question_candidate
  DROP CONSTRAINT fk_candidate_keyword,
  DROP COLUMN origin, DROP COLUMN keyword_id, DROP COLUMN category, DROP COLUMN tier_suggestion;
ALTER TABLE question DROP COLUMN category;
ALTER TABLE direction_analysis DROP COLUMN evidence, DROP COLUMN search_count;
ALTER TABLE kb_chunk DROP COLUMN heading, DROP COLUMN embedding_model;
DROP INDEX IF EXISTS uq_kb_document_hash;
ALTER TABLE kb_document
  DROP COLUMN url, DROP COLUMN content, DROP COLUMN content_hash, DROP COLUMN chunk_count,
  DROP COLUMN error, DROP COLUMN created_by, DROP COLUMN updated_at;
