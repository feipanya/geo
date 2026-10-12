-- 只撤销 RLS 与分区函数。已建的分区里可能有数据，绝不在回滚里删除，随父表在更早的迁移回滚时一并删除。
DO $$
DECLARE t TEXT;
BEGIN
  FOR t IN
    SELECT tablename FROM pg_policies WHERE schemaname = 'public' AND policyname = 'ws_isolation'
  LOOP
    EXECUTE format('DROP POLICY ws_isolation ON %I', t);
    EXECUTE format('ALTER TABLE %I NO FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I DISABLE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;
DROP FUNCTION create_monthly_partitions(DATE);
