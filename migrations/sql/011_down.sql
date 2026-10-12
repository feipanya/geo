DELETE FROM alert_rule WHERE workspace_id IS NULL AND rule_type IN
  ('balance_low','quota_reached','mention_drop','competitor_overtake','negative_spike',
   'task_failure','pending_timeout','disk','backup_failed','service_expiring');
DELETE FROM platform_dict WHERE code IN
  ('doubao','doubao_mobile','yuanbao','deepseek','qianwen','kimi','quark',
   'baiduai','weibo_zhisou','douyinai','antafu');
