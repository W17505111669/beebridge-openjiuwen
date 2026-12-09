"""分布式并发与限流原语：Redis Lua 滑动窗口限流 + SET NX PX 分布式幂等锁（离线优雅降级）。"""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import logging
import time
from typing import Any, AsyncIterator, Deque, Dict, Optional, Protocol, runtime_checkable
import uuid
import weakref

import redis as sync_redis
import redis.asyncio as aioredis
import redis.exceptions

logger = logging.getLogger(__name__)

_RATE_LIMIT_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

local cutoff = now_ms - window_ms
redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = redis.call('ZCARD', key)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_ms = window_ms
    if oldest and #oldest >= 2 then
        retry_ms = math.max(1000, window_ms - (now_ms - tonumber(oldest[2])))
    end
    return {0, math.ceil(retry_ms / 1000)}
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms + 1000)
return {1, 0}
"""

_UNLOCK_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
else
    return 0
end
"""


class IdempotencyConflictError(RuntimeError):
    """并发幂等单据锁冲突或超时未能获取互斥锁时抛出。"""


@runtime_checkable
class RateLimiterProvider(Protocol):
    """滑动窗口限流器统一契约。"""

    def reset(self) -> None:
        ...

    def check(self, client_ip: str, limit: int, now: Optional[float] = None) -> tuple[bool, int]:
        ...


class InMemorySlidingWindowRateLimiter:
    """轻量级单进程内存滑动窗口 IP 限流器（离线/无 Redis 默认回退实现）。"""

    def __init__(self, window_seconds: float = 60.0, *, max_tracked_ips: int = 2048) -> None:
        self.window_seconds = window_seconds
        self.max_tracked_ips = max_tracked_ips
        self._hits: Dict[str, Deque[float]] = {}

    def reset(self) -> None:
        self._hits.clear()

    def check(self, client_ip: str, limit: int, now: Optional[float] = None) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_seconds
        q = self._hits.setdefault(client_ip, deque())
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= limit:
            retry_after = max(1, int(self.window_seconds - (ts - q[0])) + 1)
            return False, retry_after
        q.append(ts)
        if len(self._hits) > self.max_tracked_ips:
            stale = [ip for ip, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
            for ip in stale:
                self._hits.pop(ip, None)
        return True, 0


class RedisSlidingWindowRateLimiter:
    """基于 Redis SortedSet + Lua 原子脚本的跨副本分布式滑动窗口限流器。"""

    def __init__(
        self,
        redis_url: str,
        *,
        window_seconds: float = 60.0,
        key_prefix: str = "beebridge:ratelimit:",
        client: Any = None,
    ) -> None:
        self.redis_url = redis_url
        self.window_seconds = window_seconds
        self.key_prefix = key_prefix
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = sync_redis.Redis.from_url(
                self.redis_url,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
                decode_responses=True,
            )
        return self._client

    def reset(self) -> None:
        cli = self._get_client()
        keys = list(cli.scan_iter(match=f"{self.key_prefix}*"))
        if keys:
            cli.delete(*keys)

    def check(self, client_ip: str, limit: int, now: Optional[float] = None) -> tuple[bool, int]:
        cli = self._get_client()
        ts_sec = time.time() if now is None else float(now)
        now_ms = int(ts_sec * 1000)
        window_ms = max(1000, int(self.window_seconds * 1000))
        key = f"{self.key_prefix}{client_ip}"
        member = f"{now_ms}:{uuid.uuid4().hex[:8]}"
        res = cli.eval(_RATE_LIMIT_LUA, 1, key, str(now_ms), str(window_ms), str(int(limit)), member)
        allowed = int(res[0]) == 1
        retry_after = int(res[1]) if len(res) > 1 else 0
        return allowed, retry_after


class DistributedRateLimiter:
    """Redis 优先 + 内存优雅降级的统一限流器（支持横向多副本部署）。"""

    def __init__(
        self,
        redis_url: str = "",
        *,
        window_seconds: float = 60.0,
        redis_client: Any = None,
    ) -> None:
        self.redis_url = (redis_url or "").strip()
        self.window_seconds = window_seconds
        self._memory = InMemorySlidingWindowRateLimiter(window_seconds=window_seconds)
        self._redis = (
            RedisSlidingWindowRateLimiter(
                self.redis_url or "redis://memory-mock",
                window_seconds=window_seconds,
                client=redis_client,
            )
            if (self.redis_url or redis_client is not None)
            else None
        )
        self.last_backend_mode: str = "redis" if self._redis is not None else "memory_only"

    def reset(self) -> None:
        self._memory.reset()
        if self._redis is not None:
            try:
                self._redis.reset()
            except (redis.exceptions.RedisError, OSError, RuntimeError) as exc:
                logger.warning("Redis rate limiter reset fallback to memory (%s)", exc)

    def check(self, client_ip: str, limit: int, now: Optional[float] = None) -> tuple[bool, int]:
        if self._redis is not None:
            try:
                allowed, retry_after = self._redis.check(client_ip, limit, now=now)
                self.last_backend_mode = "redis"
                return allowed, retry_after
            except (redis.exceptions.RedisError, OSError, RuntimeError) as exc:
                self.last_backend_mode = "memory_fallback"
                logger.warning("Redis rate limiter unavailable (%s); falling back to in-memory limiter", exc)
        else:
            self.last_backend_mode = "memory_only"
        return self._memory.check(client_ip, limit, now=now)


@dataclass
class _KeyLockEntry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    waiters: int = 0


_LOCAL_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[str, _KeyLockEntry]]" = (
    weakref.WeakKeyDictionary()
)


def active_local_locks_count() -> int:
    """返回当前事件循环中正在持有或等待的细粒度 idempotency_key 锁数量。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    return len(_LOCAL_LOCKS.get(loop, {}))


@runtime_checkable
class IdempotencyLockProvider(Protocol):
    """细粒度幂等单据锁统一契约。"""

    def acquire(self, key: str, *, ttl_ms: int = 120_000, wait_timeout: float = 60.0) -> AsyncIterator[None]:
        ...


class DistributedIdempotencyLock:
    """Redis `SET NX PX` 分布式幂等锁 + 进程内 asyncio.Lock 优雅降级。"""

    def __init__(
        self,
        redis_url: str = "",
        *,
        key_prefix: str = "beebridge:lock:",
        async_client: Any = None,
    ) -> None:
        self.redis_url = (redis_url or "").strip()
        self.key_prefix = key_prefix
        self._injected_client = async_client
        self.last_backend_mode: str = "redis" if (self.redis_url or async_client is not None) else "memory_only"

    @asynccontextmanager
    async def acquire(
        self,
        key: str,
        *,
        ttl_ms: int = 120_000,
        wait_timeout: float = 60.0,
    ) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        bucket = _LOCAL_LOCKS.setdefault(loop, {})
        norm_key = str(key).strip() or "__default__"
        entry = bucket.get(norm_key)
        if entry is None:
            entry = _KeyLockEntry()
            bucket[norm_key] = entry
        entry.waiters += 1
        local_acquired = False
        client: Any = None
        owns_client = False
        redis_acquired = False
        lock_key = f"{self.key_prefix}{norm_key}"
        lock_token = uuid.uuid4().hex

        try:
            try:
                if wait_timeout <= 0:
                    await asyncio.wait_for(entry.lock.acquire(), timeout=0.01)
                else:
                    await asyncio.wait_for(entry.lock.acquire(), timeout=wait_timeout)
                local_acquired = True
            except TimeoutError as exc:
                raise IdempotencyConflictError(
                    f"Idempotency key {norm_key!r} is already locked locally"
                ) from exc

            if self.redis_url or self._injected_client is not None:
                try:
                    if self._injected_client is not None:
                        client = self._injected_client
                    else:
                        client = aioredis.from_url(
                            self.redis_url,
                            socket_connect_timeout=1.0,
                            socket_timeout=1.5,
                            decode_responses=True,
                        )
                        owns_client = True

                    deadline = time.monotonic() + max(0.0, wait_timeout)
                    while True:
                        ok = await client.set(lock_key, lock_token, nx=True, px=max(1000, int(ttl_ms)))
                        if ok:
                            redis_acquired = True
                            self.last_backend_mode = "redis"
                            break
                        if time.monotonic() >= deadline:
                            raise IdempotencyConflictError(
                                f"Idempotency key {norm_key!r} is already locked in Redis ({lock_key})"
                            )
                        await asyncio.sleep(0.05)
                except IdempotencyConflictError:
                    raise
                except (redis.exceptions.RedisError, OSError, RuntimeError) as exc:
                    self.last_backend_mode = "memory_fallback"
                    logger.warning(
                        "Redis idempotency lock unavailable for %s (%s); falling back to in-process lock",
                        norm_key,
                        exc,
                    )
            else:
                self.last_backend_mode = "memory_only"

            yield
        finally:
            if redis_acquired and client is not None:
                try:
                    await client.eval(_UNLOCK_LUA, 1, lock_key, lock_token)
                except (redis.exceptions.RedisError, OSError, RuntimeError) as exc:
                    logger.warning("Redis lock unlock ignored for %s: %s", lock_key, exc)
            if owns_client and client is not None:
                try:
                    await client.aclose()
                except Exception as exc:
                    logger.debug("Ignored Redis client close error: %s", exc)
            if local_acquired:
                entry.lock.release()
            entry.waiters -= 1
            if entry.waiters <= 0 and bucket.get(norm_key) is entry:
                bucket.pop(norm_key, None)
