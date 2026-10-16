-- 源自《数据库设计》§4 ⑪，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

-- 审核记录（F-10 / F-11 / H-15）：每次通过或打回各记一条。文章上的 reject_category 只留最近一次，
-- 打回率与打回原因分布要按每次决定算（同一篇被打回两次算两次）；prompt 版本与模型照抄自文章，事后改了也能追溯
CREATE TABLE article_review (
  id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id    BIGINT NOT NULL,
  article_id      BIGINT NOT NULL,
  decision        TEXT NOT NULL CHECK (decision IN ('approved','rejected')),
  reject_category TEXT CHECK (reject_category IN
                  ('fact_error','tone_mismatch','structure','ai_flavor','compliance')),
  reject_reason   TEXT,
  prompt_version  TEXT,
  model           TEXT,
  chars_changed   INTEGER NOT NULL DEFAULT 0,   -- 决定时，模型初稿之后累计的人工增删字数（修改量）
  reviewed_by     BIGINT REFERENCES app_user(id),
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK ((decision = 'rejected') = (reject_category IS NOT NULL)),
  FOREIGN KEY (article_id, workspace_id) REFERENCES article(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX ix_article_review ON article_review (workspace_id, created_at DESC);

-- 010 的 RLS 是按当时已有的表自动发现的，之后新建的租户表要自己开（写法与 §5 一致）
ALTER TABLE article_review ENABLE ROW LEVEL SECURITY;
ALTER TABLE article_review FORCE ROW LEVEL SECURITY;
CREATE POLICY ws_isolation ON article_review
  USING (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  )
  WITH CHECK (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  );
