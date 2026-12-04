"""CheckpointerFactory registration and factory helpers for RedisKVStore."""
from __future__ import annotations

import os
from openjiuwen.core.session.checkpointer import Checkpointer, CheckpointerFactory, CheckpointerProvider
from openjiuwen.core.session.checkpointer.persistence import PersistenceCheckpointer

from openjiuwen_plugin_redis_checkpointer.redis_kv_store import RedisKVStore


@CheckpointerFactory.register("redis")
class RedisCheckpointerProvider(CheckpointerProvider):
    """Registers Redis persistence backend into openjiuwen.core.session.checkpointer.CheckpointerFactory."""

    async def create(self, conf: dict) -> Checkpointer:
        redis_url = conf.get("redis_url") or os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
        namespace = conf.get("namespace", "openjiuwen:cp")
        kv = RedisKVStore(redis_url=redis_url, namespace=namespace)
        return PersistenceCheckpointer(kv)


def register_redis_checkpointer_provider(name: str = "redis") -> None:
    """Explicitly registers RedisCheckpointerProvider into CheckpointerFactory."""
    CheckpointerFactory.register(name)(RedisCheckpointerProvider)


async def create_redis_checkpointer(
    redis_url: str = "redis://127.0.0.1:6379/0",
    *,
    namespace: str = "openjiuwen:cp",
) -> PersistenceCheckpointer:
    kv = RedisKVStore(redis_url=redis_url, namespace=namespace)
    return PersistenceCheckpointer(kv)
