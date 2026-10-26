-- 源自《数据库设计》§4 ⑦，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

CREATE TABLE article (
  id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id       BIGINT NOT NULL,
  brand_id           BIGINT NOT NULL,
  title              TEXT NOT NULL,
  body               TEXT,
  status             TEXT NOT NULL DEFAULT 'draft' CHECK (status IN
                     ('draft','pending_review','approved','rejected',
                      'scheduled','publishing','published','failed')),
  -- 来源上下文（不让用户从空白开始）
  source_type        TEXT CHECK (source_type IN
                     ('operation_suggestion','keyword_gap','negative_keyword','manual')),
  source_ref         JSONB,
  target_question_id BIGINT,
  target_keywords    TEXT[],
  -- 生成溯源
  prompt_version     TEXT,
  model              TEXT,
  -- 自动检测（审核前必须跑完）
  ai_score           NUMERIC(5,2),
  duplicate_rate     NUMERIC(5,2),
  sensitive_hits     TEXT[],
  -- 审核
  created_by         BIGINT REFERENCES app_user(id),
  reviewed_by        BIGINT REFERENCES app_user(id),
  reviewed_at        TIMESTAMPTZ,
  reject_category    TEXT CHECK (reject_category IN
                     ('fact_error','tone_mismatch','structure','ai_flavor','compliance')),
  reject_reason      TEXT,
  created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at         TIMESTAMPTZ,
  CONSTRAINT uq_article_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE,
  FOREIGN KEY (target_question_id, workspace_id) REFERENCES question(id, workspace_id) ON DELETE SET NULL (target_question_id)
);
CREATE INDEX ix_article_status ON article(workspace_id, status, updated_at DESC)
  WHERE deleted_at IS NULL;
CREATE INDEX ix_article_reject ON article(reject_category, reviewed_at DESC)
  WHERE reject_category IS NOT NULL;      -- 打回原因分布 → prompt 迭代

-- 审核留痕（diff 反哺 prompt）
CREATE TABLE article_revision (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  BIGINT NOT NULL,
  article_id    BIGINT NOT NULL,
  revision_no   INTEGER NOT NULL,
  diff          TEXT,
  edited_by     BIGINT REFERENCES app_user(id),
  note          TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (article_id, revision_no),
  FOREIGN KEY (article_id, workspace_id) REFERENCES article(id, workspace_id) ON DELETE CASCADE
);

-- ★ 发布后自动写入，进入引用追踪
CREATE TABLE article_url (
  id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id        BIGINT NOT NULL,
  article_id          BIGINT,
  brand_id            BIGINT NOT NULL,
  platform_type       TEXT,
  account_id          BIGINT,
  url                 TEXT NOT NULL,
  url_normalized      TEXT NOT NULL,
  title               TEXT,
  published_at        TIMESTAMPTZ,
  -- ★ 收录滞后期四时点
  first_referenced_at TIMESTAMPTZ,
  first_cited_at      TIMESTAMPTZ,
  first_mention_at    TIMESTAMPTZ,
  link_status         TEXT NOT NULL DEFAULT 'ok'
                      CHECK (link_status IN ('ok','dead','redirect')),
  last_checked_at     TIMESTAMPTZ,
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (workspace_id, url_normalized),
  FOREIGN KEY (article_id, workspace_id) REFERENCES article(id, workspace_id) ON DELETE SET NULL (article_id)
);
CREATE INDEX ix_aurl_lookup ON article_url(workspace_id, url_normalized);

CREATE TABLE publish_account (
  id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id        BIGINT NOT NULL,
  brand_id            BIGINT NOT NULL,
  platform_type       TEXT NOT NULL,
  account_name        TEXT NOT NULL,
  credential_ref      TEXT,                        -- 指向密钥存储，不明文存库
  daily_limit         INTEGER NOT NULL DEFAULT 3,  -- 节奏限流
  min_interval_minutes INTEGER NOT NULL DEFAULT 120,
  is_active           BOOLEAN NOT NULL DEFAULT TRUE,
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT uq_publish_account_ws UNIQUE (id, workspace_id),  -- 供子表复合外键引用
  FOREIGN KEY (brand_id, workspace_id) REFERENCES brand(id, workspace_id) ON DELETE CASCADE
);

CREATE TABLE publish_plan (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id   BIGINT NOT NULL,
  article_id     BIGINT NOT NULL,
  account_id     BIGINT NOT NULL,
  scheduled_at   TIMESTAMPTZ NOT NULL,
  status         TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN
                 ('scheduled','publishing','published','failed','cancelled')),
  published_url  TEXT,
  attempts       SMALLINT NOT NULL DEFAULT 0,
  last_error     TEXT,
  executed_at    TIMESTAMPTZ,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (article_id, workspace_id) REFERENCES article(id, workspace_id) ON DELETE CASCADE,
  FOREIGN KEY (account_id, workspace_id) REFERENCES publish_account(id, workspace_id)
);
CREATE INDEX ix_plan_due ON publish_plan(status, scheduled_at)
  WHERE status = 'scheduled';
