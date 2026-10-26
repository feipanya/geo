-- 源自《数据库设计》§4 ②，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

CREATE TABLE brand (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  name          TEXT NOT NULL,
  domain        TEXT,
  company       TEXT,
  intro         TEXT,
  audience      TEXT[],
  image_urls    TEXT[],
  is_active     BOOLEAN NOT NULL DEFAULT TRUE,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at    TIMESTAMPTZ,
  CONSTRAINT uq_brand_ws UNIQUE (id, workspace_id)   -- 供子表复合外键引用
);
CREATE INDEX ix_brand_ws ON brand(workspace_id) WHERE deleted_at IS NULL;

-- 品牌别名 → API 的 monitorKeywordAliases
CREATE TABLE brand_alias (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  alias         TEXT NOT NULL,
  is_primary    BOOLEAN NOT NULL DEFAULT FALSE,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (brand_id, alias),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

-- 产品（竞品按产品维度对标，借鉴模力指数的设计）
CREATE TABLE product (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  name          TEXT NOT NULL,
  description   TEXT,
  category      TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at    TIMESTAMPTZ,
  CONSTRAINT uq_product_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

CREATE TABLE competitor (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  vs_product_id BIGINT,  -- 在哪个产品上对标
  name          TEXT NOT NULL,
  intro         TEXT,
  domains       TEXT[],                            -- 竞品域名，用于信源三色标记
  is_auto_found BOOLEAN NOT NULL DEFAULT FALSE,    -- 来自 allRankings 自动发现
  is_confirmed  BOOLEAN NOT NULL DEFAULT TRUE,     -- 自动发现的需人工确认
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at    TIMESTAMPTZ,
  CONSTRAINT uq_competitor_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE,
  FOREIGN KEY (vs_product_id, workspace_id) REFERENCES product(id, workspace_id) ON DELETE SET NULL (vs_product_id)
);
CREATE INDEX ix_competitor_brand ON competitor(brand_id) WHERE deleted_at IS NULL;

CREATE TABLE competitor_alias (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  competitor_id BIGINT NOT NULL,
  alias         TEXT NOT NULL,
  UNIQUE (competitor_id, alias),
  FOREIGN KEY (competitor_id, workspace_id) REFERENCES competitor(id, workspace_id) ON DELETE CASCADE
);

CREATE TABLE industry_category (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  name          TEXT NOT NULL,
  sort_order    INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

-- ★★ 自有内容域名清单 —— 信源四象限诊断的前提
CREATE TABLE owned_domain (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  domain        TEXT NOT NULL,                     -- 如 zhuanlan.zhihu.com
  url_prefix    TEXT,                              -- 可选：限定到账号路径
  platform_type TEXT NOT NULL CHECK (platform_type IN
                ('official_site','wechat_mp','zhihu','baijiahao','bilibili','toutiao','other')),
  account_name  TEXT,
  note          TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX ix_owned_domain_lookup ON owned_domain(workspace_id, domain);

-- 品牌口径与禁用语，文章生成 Agent 要读
CREATE TABLE brand_guideline (
  id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id    BIGINT NOT NULL,
  brand_id        BIGINT NOT NULL UNIQUE,
  tone            TEXT,
  must_include    TEXT[],
  forbidden_words TEXT[],
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

-- 客户方向分析（P2）：客群 / 场景 / 业务方向。每次分析存一个新版本，页面取最新一版
CREATE TABLE direction_analysis (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id   BIGINT NOT NULL,
  brand_id       BIGINT NOT NULL,
  audiences      JSONB,                            -- [{name, profile, concerns, typical_questions[]}]
  scenarios      JSONB,                            -- [{name, description, priority}]
  directions     JSONB,                            -- 业务方向优先级
  model          TEXT,
  prompt_version TEXT,
  job_id         BIGINT,                           -- 关联 async_job.id
  created_by     BIGINT REFERENCES app_user(id),
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX ix_direction_brand ON direction_analysis(brand_id, created_at DESC);

-- 知识库（P2）
CREATE TABLE kb_document (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  brand_id      BIGINT NOT NULL,
  title         TEXT NOT NULL,
  source_type   TEXT CHECK (source_type IN ('upload','url','manual')),
  oss_key       TEXT,
  status        TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','processing','ready','failed')),
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT uq_kb_document_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

CREATE TABLE kb_chunk (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  document_id   BIGINT NOT NULL,
  chunk_index   INTEGER NOT NULL,
  content       TEXT NOT NULL,
  token_count   INTEGER,
  embedding     vector(1024),                      -- 维度按所选 embedding 模型调整
  FOREIGN KEY (document_id, workspace_id) REFERENCES kb_document(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX ix_kb_chunk_doc ON kb_chunk(document_id);

-- 向量索引【不在初始迁移里建】：小数据集顺序扫描更快，且结果精确。
-- 等全表 chunk 达到十万级、或 RAG 检索 p95 > 100ms 时，单独起一个迁移再建：
--   CREATE INDEX CONCURRENTLY ix_kb_chunk_vec ON kb_chunk
--     USING hnsw (embedding vector_cosine_ops);
