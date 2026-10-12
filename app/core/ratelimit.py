"""对供应商的令牌桶限流（B-14）。

gevent 下一个 Worker 有 100 个协程，并发不等于可以打爆供应商。桶放在 Redis 里，
多个进程共享同一个额度；没有 Redis（本地开发、测试）时退化为进程内的桶。
"""

import threading
import time
from typing import Protocol

import redis

# 原子地补充令牌并尝试取一个；返回需要等待的毫秒数（0 = 已取到）
_LUA = """
local key, rate, capacity, now = KEYS[1], tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1]) or capacity
local ts = tonumber(data[2]) or now
tokens = math.min(capacity, tokens + (now - ts) / 1000 * rate)
local wait = 0
if tokens >= 1 then tokens = tokens - 1 else wait = math.ceil((1 - tokens) / rate * 1000) end
redis.call('HSET', key, 'tokens', tokens, 'ts', now)
redis.call('PEXPIRE', key, 60000)
return wait
"""


class RateLimiter(Protocol):
    def acquire(self, timeout: float = 30) -> bool: ...


class InMemoryTokenBucket:
    def __init__(self, rate: float, capacity: float | None = None) -> None:
        self.rate, self.capacity = rate, capacity or max(rate, 1)
        self.tokens, self.ts = self.capacity, time.monotonic()
        self._lock = threading.Lock()

    def _try(self) -> float:
        with self._lock:
            now = time.monotonic()
            self.tokens = min(self.capacity, self.tokens + (now - self.ts) * self.rate)
            self.ts = now
            if self.tokens >= 1:
                self.tokens -= 1
                return 0
            return (1 - self.tokens) / self.rate

    def acquire(self, timeout: float = 30) -> bool:
        deadline = time.monotonic() + timeout
        while (wait := self._try()) > 0:
            if time.monotonic() + wait > deadline:
                return False
            time.sleep(wait)
        return True


class RedisTokenBucket:
    def __init__(self, client: redis.Redis, key: str, rate: float, capacity: float | None = None) -> None:
        self.client, self.key = client, key
        self.rate, self.capacity = rate, capacity or max(rate, 1)
        self._script = client.register_script(_LUA)

    def acquire(self, timeout: float = 30) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            wait_ms = int(self._script(keys=[self.key], args=[self.rate, self.capacity, int(time.time() * 1000)]))
            if wait_ms == 0:
                return True
            if time.monotonic() + wait_ms / 1000 > deadline:
                return False
            time.sleep(wait_ms / 1000)


_limiters: dict[str, RateLimiter] = {}


def provider_limiter(provider: str, rate: float, redis_url: str | None) -> RateLimiter:
    """优先用 Redis 共享额度；Redis 连不上时退化为进程内的桶（并记住这个选择）。"""
    if provider in _limiters:
        return _limiters[provider]
    limiter: RateLimiter
    try:
        if not redis_url:
            raise redis.ConnectionError("未配置 REDIS_URL")
        client = redis.Redis.from_url(redis_url, socket_timeout=2, socket_connect_timeout=2)
        client.ping()
        limiter = RedisTokenBucket(client, f"geo:ratelimit:{provider}", rate)
    except redis.RedisError:
        limiter = InMemoryTokenBucket(rate)
    _limiters[provider] = limiter
    return limiter
