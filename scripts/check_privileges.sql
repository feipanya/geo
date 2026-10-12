-- 权限自检：源自《数据库设计》§5.1，须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 用迁移角色执行，期望四条查询全部返回 0 行 / f。部署前钩子与恢复演练都要跑。

-- ① 普通表 / 分区父表：geo_app 缺少访问权限的（漏授权 → 应用报 permission denied）
SELECT c.relname
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r','p') AND NOT c.relispartition
  AND c.relname <> 'alembic_version'
  AND NOT has_table_privilege('geo_app', c.oid, 'SELECT');

-- ② 分区子表：geo_app 仍持有任何权限的（可绕过 RLS / 删审计日志）
SELECT c.relname
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r','p') AND c.relispartition
  AND has_table_privilege('geo_app', c.oid, 'SELECT,INSERT,UPDATE,DELETE');

-- ③ 审计日志父表：期望两列都是 f
SELECT has_table_privilege('geo_app', 'audit_log', 'UPDATE') AS can_update,
       has_table_privilege('geo_app', 'audit_log', 'DELETE') AS can_delete;

-- ④ 租户表之间的外键没带 workspace_id 的（可跨客户引用，见 §3.4）
--    alert_log → alert_rule 例外：全局规则 workspace_id 为 NULL，且两表仅 owner 可访问
SELECT con.conrelid::regclass AS child_table, con.conname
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
