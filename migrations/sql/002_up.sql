-- 源自《数据库设计》§4 ①，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

-- 客户（租户）
CREATE TABLE workspace (
  id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name              TEXT NOT NULL,
  slug              TEXT NOT NULL UNIQUE,
  industry          TEXT,
  status            TEXT NOT NULL DEFAULT 'trial'
                    CHECK (status IN ('trial','active','suspended','terminated','archived')),
  contact_name      TEXT,
  contact_email     CITEXT,
  -- 套餐（成本中心算毛利要用）
  plan_name         TEXT,
  monthly_quota     INTEGER,                       -- 月度检测次数上限
  service_fee       NUMERIC(12,2),                 -- 月服务费 ★ 用于"监测成本/服务费"占比
  service_start     DATE,
  service_end       DATE,
  quota_action      TEXT NOT NULL DEFAULT 'alert'
                    CHECK (quota_action IN ('alert','downgrade','stop')),
  data_retain_days  INTEGER NOT NULL DEFAULT 90,   -- 终止后数据保留期
  note              TEXT,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at        TIMESTAMPTZ
);
CREATE INDEX ix_workspace_status ON workspace(status) WHERE deleted_at IS NULL;
CREATE INDEX ix_workspace_service_end ON workspace(service_end) WHERE status = 'active';

-- 用户（user 是保留字，用 app_user）
CREATE TABLE app_user (
  id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email             CITEXT NOT NULL UNIQUE,
  password_hash     TEXT,                          -- 邀请未接受时为 NULL
  display_name      TEXT NOT NULL,
  user_type         TEXT NOT NULL CHECK (user_type IN ('internal','client')),
  is_active         BOOLEAN NOT NULL DEFAULT TRUE,
  mfa_enabled       BOOLEAN NOT NULL DEFAULT FALSE,
  mfa_secret_enc    TEXT,                          -- TOTP 密钥，应用层加密（MFA_ENCRYPTION_KEY），绝不存明文
  failed_attempts   SMALLINT NOT NULL DEFAULT 0,
  locked_until      TIMESTAMPTZ,
  last_login_at     TIMESTAMPTZ,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at        TIMESTAMPTZ
);

-- 用户 × 客户 × 角色。workspace_id 为 NULL 表示全局（owner）
CREATE TABLE user_workspace_role (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id       BIGINT NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  workspace_id  BIGINT REFERENCES workspace(id) ON DELETE CASCADE,
  role          TEXT NOT NULL CHECK (role IN ('owner','operator','reviewer','client')),
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_uwr ON user_workspace_role(user_id, COALESCE(workspace_id,0), role);
CREATE INDEX ix_uwr_ws ON user_workspace_role(workspace_id);

-- 邀请（不允许管理员代设密码）
CREATE TABLE invitation (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email         CITEXT NOT NULL,
  workspace_id  BIGINT REFERENCES workspace(id) ON DELETE CASCADE,
  role          TEXT NOT NULL CHECK (role IN ('owner','operator','reviewer','client')),
  token_hash    TEXT NOT NULL UNIQUE,
  invited_by    BIGINT REFERENCES app_user(id),
  expires_at    TIMESTAMPTZ NOT NULL,
  accepted_at   TIMESTAMPTZ,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 会话（支持强制下线）
CREATE TABLE user_session (
  id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id             BIGINT NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  refresh_token_hash  TEXT NOT NULL UNIQUE,
  ip                  INET,
  user_agent          TEXT,
  expires_at          TIMESTAMPTZ NOT NULL,
  revoked_at          TIMESTAMPTZ,
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_session_user ON user_session(user_id) WHERE revoked_at IS NULL;

-- MFA 恢复码：开启 MFA 时生成 10 个，只展示一次，只存哈希，每个只能用一次
-- （owner 强制 MFA 且只有一个 owner，手机丢失时这是除 CLI 重置外唯一的进入方式）
CREATE TABLE mfa_recovery_code (
  id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id     BIGINT NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  code_hash   TEXT NOT NULL,
  used_at     TIMESTAMPTZ,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_mfa_code_user ON mfa_recovery_code(user_id) WHERE used_at IS NULL;

-- 审计日志：append-only，按月分区
CREATE TABLE audit_log (
  id            BIGINT GENERATED ALWAYS AS IDENTITY,
  occurred_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  log_month     DATE NOT NULL,                     -- 分区键
  user_id       BIGINT,
  user_email    TEXT,                              -- 冗余，用户删除后仍可追溯
  workspace_id  BIGINT,
  action        TEXT NOT NULL,                     -- login/logout/login_failed/export/
                                                   -- permission_change/config_change/delete/view_client_data/
                                                   -- mfa_reset/recovery_code_used（刻意不加 CHECK：新动作不能因约束写不进审计）
  object_type   TEXT,
  object_id     TEXT,
  detail        JSONB,
  ip            INET,
  user_agent    TEXT,
  PRIMARY KEY (id, log_month)
) PARTITION BY RANGE (log_month);

CREATE INDEX ix_audit_ws_time  ON audit_log(workspace_id, occurred_at DESC);
CREATE INDEX ix_audit_user_time ON audit_log(user_id, occurred_at DESC);
CREATE INDEX ix_audit_action   ON audit_log(action, occurred_at DESC);

-- ★ 审计日志不可篡改（父表；各月子分区的权限由 create_monthly_partitions() 全部收回）
REVOKE UPDATE, DELETE ON audit_log FROM geo_app;
