-- 源自《数据库设计》§4 ⑭，内容须与文档逐字一致（scripts/check_doc_sql_sync.py 校验）。
-- 改表结构：先改文档，再同步到这里。

-- 按品牌查回答（看板、趋势、问答明细、最近一次检测日期……）走它：RLS 的 OR 策略用不上 workspace_id 开头的索引，
-- 只靠 RLS 的查询会扫时间窗内全部客户的分区（M7 第 5 批压测：15 个客户时「最近检测日期」每个品牌 130 ms）
CREATE INDEX ix_answer_brand ON raw_answer (brand_id, run_date DESC);

-- 应用角色每次都按实际参数规划：驱动把重复执行的语句转成服务端预备语句后，PostgreSQL 可能换成不看参数值的通用计划，
-- 分区裁不掉、行数靠猜（压测：同一个接口第 6 次起从 0.6 秒变成 16 秒）
ALTER ROLE geo_app SET plan_cache_mode = 'force_custom_plan';
