"""Production RedisKVStore implementing openjiuwen.core.foundation.store.base_kv_store.BaseKVStore."""
from __future__ import annotations

from typing import Any, List, Optional

import redis.asyncio as aioredis
from openjiuwen.core.foundation.store.base_kv_store import BaseKVStore


def _encode_kv_value(value: str | bytes) -> bytes:
    if isinstance(value, bytes):
        return b"b:" + value
    return b"s:" + str(value).encode("utf-8")


def _decode_kv_value(raw: Optional[bytes]) -> str | bytes | None:
    if raw is None:
        return None
    if raw.startswith(b"b:"):
        return raw[2:]
    if raw.startswith(b"s:"):
        return raw[2:].decode("utf-8")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


class _RedisPipelineWrapper:
    """Pipelined batch mutator matching BaseKVStore.pipeline() contract."""

    def __init__(self, store: "RedisKVStore") -> None:
        self._store = store
        self._pipe = store.client.pipeline(transaction=True)

    def set(self, key: str, value: str | bytes) -> "_RedisPipelineWrapper":
        self._pipe.set(self._store.prefixed(key), _encode_kv_value(value))
        return self

    def delete(self, key: str) -> "_RedisPipelineWrapper":
        self._pipe.delete(self._store.prefixed(key))
        return self

    async def execute(self) -> List[Any]:
        return list(await self._pipe.execute())


class RedisKVStore(BaseKVStore):
    """Namespace-isolated, binary-safe Redis implementation of openJiuwen BaseKVStore."""

    def __init__(
        self,
        redis_url: str = "redis://127.0.0.1:6379/0",
        *,
        namespace: str = "openjiuwen:kv",
    ) -> None:
        self.redis_url = redis_url
        self.namespace = namespace.rstrip(":")
        self.client: aioredis.Redis = aioredis.from_url(redis_url, decode_responses=False)

    def prefixed(self, key: str) -> str:
        return f"{self.namespace}:{key}" if self.namespace else key

    def _strip_prefix(self, raw_key: bytes | str) -> str:
        text = raw_key.decode("utf-8") if isinstance(raw_key, bytes) else str(raw_key)
        prefix = f"{self.namespace}:" if self.namespace else ""
        return text[len(prefix):] if prefix and text.startswith(prefix) else text

    async def set(self, key: str, value: str | bytes) -> None:
        await self.client.set(self.prefixed(key), _encode_kv_value(value))

    async def get(self, key: str) -> str | bytes | None:
        return _decode_kv_value(await self.client.get(self.prefixed(key)))

    async def exists(self, key: str) -> bool:
        return bool(await self.client.exists(self.prefixed(key)))

    async def delete(self, key: str) -> None:
        await self.client.delete(self.prefixed(key))

    async def exclusive_set(self, key: str, value: str | bytes, expiry: int | None = None) -> bool:
        ok = await self.client.set(self.prefixed(key), _encode_kv_value(value), nx=True, ex=expiry)
        return bool(ok)

    async def mget(self, keys: List[str]) -> List[str | bytes | None]:
        if not keys:
            return []
        raws = await self.client.mget([self.prefixed(k) for k in keys])
        return [_decode_kv_value(r) for r in raws]

    async def batch_delete(self, keys: List[str], batch_size: Optional[int] = None) -> int:
        if not keys:
            return 0
        size = max(1, int(batch_size or 200))
        deleted = 0
        for i in range(0, len(keys), size):
            chunk = [self.prefixed(k) for k in keys[i : i + size]]
            deleted += int(await self.client.delete(*chunk))
        return deleted

    async def get_by_prefix(self, prefix: str) -> dict[str, str | bytes]:
        pattern = f"{self.prefixed(prefix)}*"
        matched_keys: List[bytes] = []
        async for k in self.client.scan_iter(match=pattern):
            matched_keys.append(k)
        if not matched_keys:
            return {}
        raws = await self.client.mget(matched_keys)
        result: dict[str, str | bytes] = {}
        for k, val in zip(matched_keys, raws, strict=True):
            decoded = _decode_kv_value(val)
            if decoded is not None:
                result[self._strip_prefix(k)] = decoded
        return result

    async def delete_by_prefix(self, prefix: str, batch_size: Optional[int] = None) -> None:
        pattern = f"{self.prefixed(prefix)}*"
        matched_keys = [k async for k in self.client.scan_iter(match=pattern)]
        if not matched_keys:
            return
        size = max(1, int(batch_size or 200))
        for i in range(0, len(matched_keys), size):
            await self.client.delete(*matched_keys[i : i + size])

    def pipeline(self) -> _RedisPipelineWrapper:
        return _RedisPipelineWrapper(self)

    async def aclose(self) -> None:
        await self.client.aclose()
