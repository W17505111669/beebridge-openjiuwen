"""Example: GraphInterrupt HITL checkpoint persisted to Redis survives process/store restart."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from openjiuwen.core.graph.pregel.base import GraphInterrupt, Interrupt

from openjiuwen_plugin_redis_checkpointer import RedisKVStore


async def main() -> None:
    redis_url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    ns = f"demo:cp:{uuid.uuid4().hex[:6]}"
    interrupt_id = f"INT-{uuid.uuid4().hex[:8].upper()}"

    # Simulated Process #1: graph halts with GraphInterrupt and persists state to Redis
    store1 = RedisKVStore(redis_url=redis_url, namespace=ns)
    gi = GraphInterrupt(Interrupt({"interrupt_id": interrupt_id, "reason": "High-risk transfer >= 50000", "status": "PENDING"}))
    intr = gi.value[0] if isinstance(gi.value, tuple) else gi.value
    await store1.set(interrupt_id, json.dumps(intr.value, ensure_ascii=False))
    await store1.aclose()
    del store1

    # Simulated Process #2 (fresh process/store): restores state from Redis and approves
    store2 = RedisKVStore(redis_url=redis_url, namespace=ns)
    restored_raw = await store2.get(interrupt_id)
    assert isinstance(restored_raw, str)
    restored = json.loads(restored_raw)
    restored["status"] = "APPROVED"
    await store2.set(interrupt_id, json.dumps(restored, ensure_ascii=False))
    final = json.loads(str(await store2.get(interrupt_id)))
    assert final["status"] == "APPROVED"

    await store2.delete_by_prefix("")
    await store2.aclose()
    print(f"HITL RESTART RECOVERY OK: {interrupt_id} -> {final['status']}")


if __name__ == "__main__":
    asyncio.run(main())
