"""Standalone contract tests for openJiuwen #3359 (RedisKVStore + CheckpointerFactory)."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys
import uuid

import pytest


def _load_asset_module(rel: str, name: str):
    root = Path(__file__).resolve().parents[3]
    path = root / "ecosystem_assets" / "openjiuwen-plugin-redis-checkpointer" / "src" / rel
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_redis_kv_store_implements_all_base_kv_contract_and_factory() -> None:
    asset_src = str(
        Path(__file__).resolve().parents[3]
        / "ecosystem_assets"
        / "openjiuwen-plugin-redis-checkpointer"
        / "src"
    )
    if asset_src not in sys.path:
        sys.path.insert(0, asset_src)

    from openjiuwen.core.foundation.store.base_kv_store import BaseKVStore
    from openjiuwen.core.session.checkpointer import CheckpointerFactory
    from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerConfig
    from openjiuwen_plugin_redis_checkpointer.redis_kv_store import RedisKVStore
    import openjiuwen_plugin_redis_checkpointer.checkpointer_factory as _reg  # noqa: F401

    assert issubclass(RedisKVStore, BaseKVStore)

    async def _run() -> None:
        ns = f"pr3359:test:{uuid.uuid4().hex[:6]}"
        store = RedisKVStore(redis_url="redis://127.0.0.1:6379/0", namespace=ns)
        try:
            await store.set("k1", "v1")
            await store.set("k2", b"\x00\x01\xff")
            assert await store.exists("k1") is True
            assert await store.get("k1") == "v1"
            assert await store.get("k2") == b"\x00\x01\xff"
            assert await store.mget(["k1", "k2", "missing"]) == ["v1", b"\x00\x01\xff", None]
            assert await store.exclusive_set("lock", "1", expiry=5) is True
            assert await store.exclusive_set("lock", "2", expiry=5) is False
            pref = await store.get_by_prefix("k")
            assert pref == {"k1": "v1", "k2": b"\x00\x01\xff"}
            await store.pipeline().set("p1", "pv1").delete("k1").execute()
            assert await store.exists("k1") is False
            assert await store.get("p1") == "pv1"
            assert await store.batch_delete(["p1"]) == 1
            cp = await CheckpointerFactory.create(
                CheckpointerConfig(type="redis", conf={"redis_url": "redis://127.0.0.1:6379/0", "namespace": ns})
            )
            assert cp is not None
        finally:
            await store.delete_by_prefix("")
            await store.aclose()

    try:
        asyncio.run(_run())
    except OSError as exc:
        pytest.skip(f"Local Redis not reachable: {exc}")
