DELETE FROM system_setting WHERE key IN ('export_limits', 'delivery_brand');
DELETE FROM llm_route_config WHERE task_type = 'report';
DROP TABLE delivery_setting;
DROP INDEX IF EXISTS uq_report_version;
ALTER TABLE report
  DROP COLUMN origin, DROP COLUMN data_snapshot, DROP COLUMN data_as_of, DROP COLUMN draft_md,
  DROP COLUMN error, DROP COLUMN pushed_at, DROP COLUMN push_result;
ALTER TABLE alert_log DROP COLUMN push_attempts;
ALTER TABLE invitation DROP CONSTRAINT ck_invitation_scope, DROP COLUMN revoked_at;
DROP INDEX IF EXISTS uq_uwr_client;
ALTER TABLE user_workspace_role DROP CONSTRAINT ck_uwr_scope;
