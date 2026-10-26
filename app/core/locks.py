"""跨进程互斥（尝试即走，不排队）：Redis `SET NX EX`，释放时比对令牌，不会误删别人的锁。

用于「同一件事可能被几条路径同时触发」的长任务，比如归因预生成：检测收尾、每日兜底、手动重新生成
可能撞在一起，而调用大模型期间不能持有数据库连接，没法用数据库锁。
Redis 连不上时退化为进程内的锁（本地开发、单进程测试），并记住这个选择。
"""

import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import redis

from app.config import get_settings
from app.core.logging import get_logger

log = get_logger(__name__)
PREFIX = "geo:lock:"
_RELEASE = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) else return 0 end"

_client: redis.Redis | None = None
_unavailable = False
_local: set[str] = set()
_local_lock = threading.Lock()


def _redis() -> redis.Redis | None:
    global _client, _unavailable
    if _client is None and not _unavailable:
        try:
            client = redis.Redis.from_url(get_settings().redis_url, socket_timeout=2, socket_connect_timeout=2)
            client.ping()
            _client = client
        except redis.RedisError:
            log.warning("lock_fallback_local")
            _unavailable = True
    return _client


@contextmanager
def try_lock(key: str, ttl_seconds: int) -> Iterator[bool]:
    """拿到锁时 yield True；别人持有时 yield False（调用方自行跳过）。ttl 兜底进程崩溃后的释放。"""
    client, token, name = _redis(), uuid.uuid4().hex, PREFIX + key
    if client is not None:
        got = bool(client.set(name, token, nx=True, ex=ttl_seconds))
        try:
            yield got
        finally:
            if got:
                client.eval(_RELEASE, 1, name, token)
        return
    with _local_lock:
        got = name not in _local
        _local.add(name)
    try:
        yield got
    finally:
        if got:
            with _local_lock:
                _local.discard(name)
