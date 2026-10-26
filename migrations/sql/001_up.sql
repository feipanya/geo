-- 源自《数据库设计》§1。扩展块须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。

CREATE EXTENSION IF NOT EXISTS vector;      -- pgvector，知识库 RAG
CREATE EXTENSION IF NOT EXISTS citext;      -- 大小写不敏感邮箱
CREATE EXTENSION IF NOT EXISTS pg_trgm;     -- 模糊搜索

-- 专用应用角色 geo_app（RLS 前提：应用必须用非 owner 角色连接）。
-- 角色是集群级对象：已存在则沿用；不存在时密码由迁移脚本经参数化的
-- set_config('geo.app_password', …) 传入，不拼接进 SQL。
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'geo_app') THEN
    IF coalesce(current_setting('geo.app_password', true), '') = '' THEN
      RAISE EXCEPTION 'geo_app 角色不存在，且未提供 GEO_APP_PASSWORD';
    END IF;
    EXECUTE format('CREATE ROLE geo_app LOGIN PASSWORD %L', current_setting('geo.app_password'));
  END IF;
END $$;

-- 忘了提交的事务 60 秒后被强制断开（《部署与运维方案》§3.1）
ALTER ROLE geo_app SET idle_in_transaction_session_timeout = '60s';

GRANT USAGE ON SCHEMA public TO geo_app;

-- ⚠️ 不能用 GRANT ... ON ALL TABLES：此刻还没有业务表。改用默认权限，
--    之后由本迁移角色创建的表/序列自动授权给 geo_app（《数据库设计》§1）
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO geo_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO geo_app;
