-- 源自《数据库设计》§4 ⑤，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

CREATE TABLE cost_record (
  id            BIGINT GENERATED ALWAYS AS IDENTITY,
  workspace_id  BIGINT NOT NULL,
  run_date      DATE   NOT NULL,
  source        TEXT   NOT NULL CHECK (source IN ('geo_api','llm')),
  provider      TEXT,
  platform_code TEXT,
  mode          TEXT,
  model         TEXT,
  ref_type      TEXT,
  ref_id        BIGINT,
  amount        NUMERIC(12,4) NOT NULL,
  input_tokens  INTEGER,
  output_tokens INTEGER,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (id, run_date)
) PARTITION BY RANGE (run_date);
CREATE INDEX ix_cost_ws ON cost_record(workspace_id, run_date DESC, source);

CREATE TABLE daily_cost_summary (
  workspace_id  BIGINT NOT NULL,
  stat_date     DATE   NOT NULL,
  source        TEXT   NOT NULL,
  call_count    INTEGER NOT NULL DEFAULT 0,
  total_amount  NUMERIC(12,4) NOT NULL DEFAULT 0,
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (workspace_id, stat_date, source)
);

CREATE TABLE reconciliation_log (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  stat_date     DATE NOT NULL,
  provider      TEXT NOT NULL,
  local_count   INTEGER, local_amount  NUMERIC(12,4),
  remote_count  INTEGER, remote_amount NUMERIC(12,4),
  diff_rate     NUMERIC(8,4),
  status        TEXT NOT NULL CHECK (status IN ('ok','warn','error')),
  checked_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (stat_date, provider)
);
