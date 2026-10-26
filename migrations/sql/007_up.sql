-- 源自《数据库设计》§4 ⑥，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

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
