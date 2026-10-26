-- 011 seed_dict（《数据库设计》§8）：平台字典与默认告警规则。

-- 平台字典：目前文档里出现过的平台。模力指数共 16 个平台，其余接入时按供应商文档补全（H-19）。
-- supports_reasoning 先按默认 TRUE，接入后按实测修正（不支持深度思考的平台会被降级为 search）。
INSERT INTO platform_dict (code, name, is_mobile, sort_order) VALUES
  ('doubao',        '豆包',           FALSE, 10),
  ('doubao_mobile', '豆包（移动端）', TRUE,  11),
  ('yuanbao',       '腾讯元宝',       FALSE, 20),
  ('deepseek',      'DeepSeek',       FALSE, 30),
  ('qianwen',       '通义千问',       FALSE, 40),
  ('kimi',          'Kimi',           FALSE, 50),
  ('quark',         '夸克',           FALSE, 60),
  ('baiduai',       '百度 AI',        FALSE, 70),
  ('weibo_zhisou',  '微博智搜',       FALSE, 80),
  ('douyinai',      '抖音 AI',        FALSE, 90),
  ('antafu',        '蚂蚁阿福',       FALSE, 100)
ON CONFLICT (code) DO NOTHING;

-- 默认全局告警规则（workspace_id 为 NULL）。阈值取自《运维手册》§2 与《技术方案》§9.3。
-- 渠道与接收人上线前在配置里补齐；心跳缺失由外部服务告警，不在此列。
INSERT INTO alert_rule (workspace_id, rule_type, threshold, channels, silence_minutes) VALUES
  (NULL, 'balance_low',         '{"runway_days": 7}',                                                  ARRAY['wecom'], 360),
  (NULL, 'quota_reached',       '{"percents": [80, 100]}',                                             ARRAY['wecom'], 1440),
  (NULL, 'mention_drop',        '{"window_days": 7, "min_samples": 30, "min_z": 2, "min_change_pp": 5}', ARRAY['wecom'], 1440),
  (NULL, 'competitor_overtake', '{}',                                                                  ARRAY['wecom'], 1440),
  (NULL, 'negative_spike',      '{"min_new": 3}',                                                      ARRAY['wecom'], 1440),
  (NULL, 'task_failure',        '{"rate": 0.10}',                                                      ARRAY['wecom'], 60),
  (NULL, 'pending_timeout',     '{"count": 10}',                                                       ARRAY['wecom'], 60),
  (NULL, 'disk',                '{"percent": 85}',                                                     ARRAY['wecom'], 360),
  (NULL, 'backup_failed',       '{}',                                                                  ARRAY['wecom'], 60),
  (NULL, 'service_expiring',    '{"days": [30, 15, 7]}',                                               ARRAY['wecom'], 1440);
