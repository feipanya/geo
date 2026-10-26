-- 源自《数据库设计》§4 ⑩，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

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

-- 默认数据（《开发执行方案》§4.1）：不覆盖线上已改过的配置
INSERT INTO llm_route_config (task_type, provider, model, fallback_provider, fallback_model, max_tokens, options) VALUES
  ('article_gen', 'anthropic', 'claude-opus-5-5',   'anthropic', 'claude-sonnet-5-5', 16000, '{"effort": "medium"}'),
  ('ai_detect',   'anthropic', 'claude-sonnet-5-5', 'anthropic', 'claude-haiku-5-5',  8000,  '{"effort": "low"}'),
  ('expand',      'anthropic', 'claude-sonnet-5-5', 'anthropic', 'claude-haiku-5-5',  8000,  '{"effort": "low"}'),
  ('classify',    'anthropic', 'claude-haiku-5-5',  NULL,        NULL,                4000,  '{"effort": "low"}'),
  ('direction',   'anthropic', 'claude-opus-5-5',   'anthropic', 'claude-sonnet-5-5', 16000,
   '{"effort": "medium", "web_search": {"max_uses": 5}}')
ON CONFLICT (task_type) DO NOTHING;

-- 单价补充：联网搜索按次计费；embedding 按推荐配置（百炼 text-embedding-v3）给默认价。已配置的同名项不覆盖
UPDATE system_setting
   SET value = jsonb_set(
                 jsonb_set(value, '{tools}',
                   '{"anthropic/web_search": {"per_call": "0.01", "currency": "USD"}}'::jsonb
                   || COALESCE(value->'tools', '{}'::jsonb)),
                 '{models}',
                 '{"bailian/text-embedding-v3": {"input": "0.50", "output": "0", "currency": "CNY"}}'::jsonb
                 || COALESCE(value->'models', '{}'::jsonb))
 WHERE key = 'llm_prices';
