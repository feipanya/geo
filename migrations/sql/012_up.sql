-- 012 m3_analysis_llm（《数据库设计》§4 ⑨、§8）：M3 运营价值层只补列与约束，不新增表。
-- 第一段源自《数据库设计》§4 ⑨，须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。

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

-- 默认数据（《开发执行方案》§4.1）：不覆盖线上已改过的配置
INSERT INTO llm_route_config (task_type, provider, model, fallback_provider, fallback_model, max_tokens, options) VALUES
  ('attribution', 'anthropic', 'claude-opus-5-5',   'anthropic', 'claude-sonnet-5-5', 16000, '{"effort": "medium"}'),
  ('suggestion',  'anthropic', 'claude-sonnet-5-5', 'anthropic', 'claude-haiku-5-5',  8000,  '{"effort": "medium"}'),
  ('answer_fill', 'anthropic', 'claude-haiku-5-5',  NULL,        NULL,                4000,  '{"effort": "low"}')
ON CONFLICT (task_type) DO NOTHING;

-- 单价：每百万 token；外币按 fx 折人民币。Haiku 的价格是 10 万 token 以内的档位（本系统的输入远小于此）
INSERT INTO system_setting (key, value, description) VALUES
  ('llm_prices',
   '{"fx": {"CNY": "1", "USD": "7.20"},
     "models": {
       "anthropic/claude-opus-5-5":   {"input": "4.00", "output": "20.00", "currency": "USD"},
       "anthropic/claude-sonnet-5-5": {"input": "2.00", "output": "10.00", "currency": "USD"},
       "anthropic/claude-haiku-5-5":  {"input": "0.10", "output": "0.50",  "currency": "USD"}}}',
   '大模型单价（每百万 token），外币按 fx 折人民币；汇率部署时按实际修正（《开发执行方案》§4.1）')
ON CONFLICT (key) DO NOTHING;
