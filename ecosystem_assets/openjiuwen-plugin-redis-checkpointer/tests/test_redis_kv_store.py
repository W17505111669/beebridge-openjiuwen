from __future__ import annotations

import os
import uuid
import pytest

from openjiuwen_plugin_redis_checkpointer import (
    RedisKVStore,
    create_redis_checkpointer,
)

REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")


@pytest.mark.asyncio
async def test_redis_kv_store_full_base_kv_contract() -> None:
    ns = f"test:rkv:{uuid.uuid4().hex[:8]}"
    kv = RedisKVStore(redis_url=REDIS_URL, namespace=ns)
    try:
        # String + Binary safe roundtrip
        await kv.set("txt_key", "hello-openjiuwen")
        await kv.set("bin_key", b"\x00\x01\xfe\xff")
        assert await kv.exists("txt_key") is True
        assert await kv.get("txt_key") == "hello-openjiuwen"
        assert await kv.get("bin_key") == b"\x00\x01\xfe\xff"

        # Exclusive lock semantics
        assert await kv.exclusive_set("lock_1", "owner_a", expiry=10) is True
        assert await kv.exclusive_set("lock_1", "owner_b", expiry=10) is False

        # Pipelined batch set + mget + prefix scan
        pipe = kv.pipeline()
        pipe.set("cp:1", "step1").set("cp:2", "step2").delete("lock_1")
        await pipe.execute()

        vals = await kv.mget(["cp:1", "cp:2", "lock_1"])
        assert vals == ["step1", "step2", None]

        pref = await kv.get_by_prefix("cp:")
        assert pref == {"cp:1": "step1", "cp:2": "step2"}

        # Simulated process restart: fresh RedisKVStore reads same namespace
        kv2 = RedisKVStore(redis_url=REDIS_URL, namespace=ns)
        assert await kv2.get("cp:2") == "step2"
        await kv2.aclose()

        # Checkpointer factory smoke check
        cp = await create_redis_checkpointer(REDIS_URL, namespace=f"{ns}:cp")
        assert cp is not None
        await cp._kv_store.aclose()  # type: ignore[attr-defined]
    finally:
        await kv.delete_by_prefix("")
        await kv.aclose()
