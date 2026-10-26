-- 源自《数据库设计》§4 ③，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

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
