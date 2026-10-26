-- 源自《数据库设计》§4 ⑫，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

-- 账号分列（H-05）：owner 是全局角色、其余角色必须绑定客户（应用层早已这样校验，这里落成约束）；
-- 客户账号只读单个客户，一个客户账号只能绑一个客户
ALTER TABLE user_workspace_role
  ADD CONSTRAINT ck_uwr_scope CHECK ((role = 'owner') = (workspace_id IS NULL));
CREATE UNIQUE INDEX uq_uwr_client ON user_workspace_role (user_id) WHERE role = 'client';
ALTER TABLE invitation
  ADD COLUMN revoked_at TIMESTAMPTZ,                -- 撤销的邀请链接立即失效
  ADD CONSTRAINT ck_invitation_scope CHECK ((role = 'owner') = (workspace_id IS NULL));

-- 告警推送失败重推（M5 告警链路）：high / critical 级全部渠道都失败的，由 retry-alerts 重推，最多 3 次
ALTER TABLE alert_log ADD COLUMN push_attempts SMALLINT NOT NULL DEFAULT 1;

-- 复盘报告（G-01 / G-02）：起草时把用到的数字整份存进快照，预览、PPT 与数字校验都只读快照——
-- 已发布的报告不随后续人工校正变动（《技术方案》§9）。重新起草 = 同一品牌同一周期的新版本
ALTER TABLE report
  ADD COLUMN origin        TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual','scheduled')),
  ADD COLUMN data_snapshot JSONB,                   -- 指标、按平台拆分、竞品、本期动作、效果、下期计划素材
  ADD COLUMN data_as_of    TIMESTAMPTZ,             -- 数据截取时间，报告上注明
  ADD COLUMN draft_md      TEXT,                    -- 模型初稿；content_md 是人工改过的终稿
  ADD COLUMN error         TEXT,
  ADD COLUMN pushed_at     TIMESTAMPTZ,
  ADD COLUMN push_result   JSONB;                   -- 推送给客户的各渠道结果（G-06）
CREATE UNIQUE INDEX uq_report_version ON report (brand_id, period_start, period_end, version);

-- 客户交付设置（G-06 / G-07）：白标、报告周期、客户侧推送渠道。每个客户最多一行，没有行 = 全部默认。
-- webhook 地址本身就是凭据（拿到就能往客户群里发消息）：应用层加密后存，接口只返回「已配置」，不回显
CREATE TABLE delivery_setting (
  workspace_id       BIGINT PRIMARY KEY REFERENCES workspace(id) ON DELETE CASCADE,
  display_name       TEXT,                          -- 交付品牌名，覆盖全局（system_setting.delivery_brand）
  logo_oss_key       TEXT,                          -- 交付品牌 logo，覆盖全局
  report_cycle       TEXT NOT NULL DEFAULT 'off' CHECK (report_cycle IN ('off','weekly','monthly')),
  wecom_webhook_enc  TEXT,
  feishu_webhook_enc TEXT,
  feishu_secret_enc  TEXT,                          -- 飞书机器人开了签名校验时的密钥
  push_emails        TEXT[],
  updated_by         BIGINT REFERENCES app_user(id),
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE delivery_setting ENABLE ROW LEVEL SECURITY;
ALTER TABLE delivery_setting FORCE ROW LEVEL SECURITY;
CREATE POLICY ws_isolation ON delivery_setting
  USING (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  )
  WITH CHECK (
    current_setting('app.is_owner', true) = 'on'
    OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  );

-- 默认数据（《开发执行方案》§4.1、§6 M5）：不覆盖线上已改过的配置
INSERT INTO llm_route_config (task_type, provider, model, fallback_provider, fallback_model, max_tokens, options) VALUES
  ('report', 'anthropic', 'claude-sonnet-5-5', 'anthropic', 'claude-opus-5-5', 16000, '{"effort": "medium"}')
ON CONFLICT (task_type) DO NOTHING;

INSERT INTO system_setting (key, value, description) VALUES
  ('export_limits', '{"operator": 50, "client": 20}', '每个账号每个业务日的导出次数上限（G-05）；owner 不限')
ON CONFLICT (key) DO NOTHING;
