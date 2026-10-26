"""Celery 应用。Worker 由 Supervisor 常驻启动（《部署与运维方案》§3）：

    celery -A app.tasks.celery_app worker -P gevent -c 100 --loglevel=INFO

- gevent 协程池：95% 的时间在等 HTTP，prefork 只能开 2–4 个进程
- 不配结果后端：任务状态以 async_job 表为准（A-16）
- 计划任务只入队、不执行，由宝塔计划任务调用 CLI（不用 Celery Beat）
"""

import os

os.environ.setdefault("DB_POOL_PROFILE", "worker")  # 连接池按 Worker 预算：20 / 0

from celery import Celery  # noqa: E402

from app.config import get_settings  # noqa: E402

settings = get_settings()

celery = Celery(
    "geo",
    broker=settings.redis_url,
    include=["app.tasks.analysis", "app.tasks.content", "app.tasks.jobs", "app.tasks.monitor"],
)
celery.conf.update(
    task_ignore_result=True,
    task_acks_late=True,  # Worker 中途崩溃时任务回到队列；任务本身须幂等
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    timezone="Asia/Shanghai",
    enable_utc=True,
    # 测试环境同步执行：投递即在当前进程里跑完，不需要 Redis 与 Worker
    task_always_eager=settings.env == "test",
    task_eager_propagates=True,
)
