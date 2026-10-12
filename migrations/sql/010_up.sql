-- 010 partitions_and_rls（《数据库设计》§8）：必须在全部分区父表（002/005/006/009）建完后执行。

-- ① 分区函数 + 初始分区：源自《数据库设计》§6，须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）
-- 建分区（run_date 与 log_month 两类）
CREATE OR REPLACE FUNCTION create_monthly_partitions(target_month DATE)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  t TEXT;
  p TEXT;
  start_d DATE := date_trunc('month', target_month)::DATE;
  end_d   DATE := (date_trunc('month', target_month) + INTERVAL '1 month')::DATE;
  suffix  TEXT := to_char(start_d, 'YYYYMM');
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'raw_answer','answer_reference','answer_brand_ranking',
    'answer_keyword_eval','answer_video','cost_record','llm_call_log','audit_log'
  ] LOOP
    p := t || '_' || suffix;
    EXECUTE format(
      'CREATE TABLE IF NOT EXISTS %I PARTITION OF %I FOR VALUES FROM (%L) TO (%L)',
      p, t, start_d, end_d);
    -- ★ 子分区不给 geo_app 任何权限：只能经父表访问，RLS 与审计 append-only 才生效（见 §1）
    --   对已存在的分区重复执行也安全，可用于补救
    EXECUTE format('REVOKE ALL ON %I FROM geo_app', p);
  END LOOP;
END $$;

-- 初始化：本月 + 未来 3 个月
-- ⚠️ 必须加 ::DATE —— DATE + INTERVAL 的结果是 timestamp，不加会报
--    function create_monthly_partitions(timestamp without time zone) does not exist（已实测）
SELECT create_monthly_partitions(CURRENT_DATE);
SELECT create_monthly_partitions((CURRENT_DATE + INTERVAL '1 month')::DATE);
SELECT create_monthly_partitions((CURRENT_DATE + INTERVAL '2 month')::DATE);
SELECT create_monthly_partitions((CURRENT_DATE + INTERVAL '3 month')::DATE);

-- ② RLS：给所有带 workspace_id 的普通表 / 分区父表启用并强制 RLS（《数据库设计》§5）。
--    按列自动发现，新加的租户表不会漏；视图靠 security_invoker 继承底表策略。
--    workspace_id 可为 NULL 的表（全局告警规则、系统级异步任务等），NULL 行只在 owner 上下文可见。
DO $$
DECLARE t TEXT;
BEGIN
  FOR t IN
    SELECT c.relname
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'workspace_id' AND NOT a.attisdropped
    WHERE n.nspname = 'public' AND c.relkind IN ('r','p') AND NOT c.relispartition
    ORDER BY c.relname
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$
      CREATE POLICY ws_isolation ON %I
        USING (
          current_setting('app.is_owner', true) = 'on'
          OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
        )
        WITH CHECK (
          current_setting('app.is_owner', true) = 'on'
          OR workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
        )$p$, t);
  END LOOP;
END $$;

-- ③ 权限自检（《数据库设计》§5.1 的四条查询），任一不通过则整个迁移回滚
DO $$
DECLARE bad TEXT;
BEGIN
  SELECT string_agg(c.relname, ', ') INTO bad
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'public' AND c.relkind IN ('r','p') AND NOT c.relispartition
    AND c.relname <> 'alembic_version'
    AND NOT has_table_privilege('geo_app', c.oid, 'SELECT');
  IF bad IS NOT NULL THEN RAISE EXCEPTION '权限自检①失败，geo_app 缺少访问权限：%', bad; END IF;

  SELECT string_agg(c.relname, ', ') INTO bad
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'public' AND c.relkind IN ('r','p') AND c.relispartition
    AND has_table_privilege('geo_app', c.oid, 'SELECT,INSERT,UPDATE,DELETE');
  IF bad IS NOT NULL THEN RAISE EXCEPTION '权限自检②失败，geo_app 持有分区子表权限：%', bad; END IF;

  IF has_table_privilege('geo_app', 'audit_log', 'UPDATE')
     OR has_table_privilege('geo_app', 'audit_log', 'DELETE') THEN
    RAISE EXCEPTION '权限自检③失败，geo_app 可修改或删除审计日志';
  END IF;

  SELECT string_agg(con.conrelid::regclass || '.' || con.conname, ', ') INTO bad
  FROM pg_constraint con
  WHERE con.contype = 'f' AND con.conparentid = 0
    AND con.connamespace = 'public'::regnamespace
    AND con.confrelid <> 'workspace'::regclass
    AND con.conrelid <> 'alert_log'::regclass
    AND EXISTS (SELECT 1 FROM pg_attribute a
                WHERE a.attrelid = con.confrelid AND a.attname = 'workspace_id')
    AND NOT EXISTS (SELECT 1 FROM pg_attribute a
                    WHERE a.attrelid = con.conrelid AND a.attnum = ANY (con.conkey)
                      AND a.attname = 'workspace_id');
  IF bad IS NOT NULL THEN RAISE EXCEPTION '权限自检④失败，外键未带 workspace_id：%', bad; END IF;
END $$;

-- ②b workspace 表本身：源自《数据库设计》§5，须与文档逐字一致
ALTER TABLE workspace ENABLE ROW LEVEL SECURITY;
ALTER TABLE workspace FORCE ROW LEVEL SECURITY;
CREATE POLICY ws_isolation ON workspace
  USING (
    current_setting('app.is_owner', true) = 'on'
    OR id = NULLIF(current_setting('app.workspace_id', true), '')::BIGINT
  )
  WITH CHECK (current_setting('app.is_owner', true) = 'on');
