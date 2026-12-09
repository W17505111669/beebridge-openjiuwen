# Upstream PR Draft for `openJiuwen-ai/agent-core#3359`

- **Target Repository**: `https://github.com/openJiuwen-ai/agent-core` (GitCode mirror: `https://gitcode.com/openJiuwen/agent-core`)
- **Linked Issue**: `https://github.com/openJiuwen-ai/agent-core/issues/3359`
- **Proposed PR Title**: `feat(checkpointer): add async RedisKVStore(BaseKVStore) and register "redis" provider in CheckpointerFactory`
- **Patch File**: `docs/upstream_prs/agent-core-3359/feat_redis_base_kv_store_checkpointer.patch`
- **Test File**: `docs/upstream_prs/agent-core-3359/test_redis_kv_store_and_factory.py`

---

## Root Cause

`openjiuwen/core/session/checkpointer/checkpointer.py` explicitly documents `"redis"` in `get_checkpointer(store_type)` (line 92), yet `openjiuwen==0.1.21` only ships `in_memory`, `shelve`, and SQLAlchemy `db` KV backends. Multi-process / containerized deployments running `GraphInterrupt` lose `PENDING` HITL checkpoints across restarts unless an external `BaseKVStore` plugin is manually wired.

## Minimal Fix

1. Add `openjiuwen/core/foundation/store/kv/redis_kv_store.py` implementing all 10 `BaseKVStore` contract methods (`set`, `get`, `exists`, `delete`, `exclusive_set`, `mget`, `batch_delete`, `get_by_prefix`, `delete_by_prefix`, `pipeline`) with `b"s:"` / `b"b:"` binary-safe framing and `SCAN`-based prefix scans.
2. Add `openjiuwen/core/session/checkpointer/redis.py` registering `RedisCheckpointerProvider` via `@CheckpointerFactory.register("redis")`.
3. Import `openjiuwen.core.session.checkpointer.redis` lazily inside `CheckpointerFactory.create()` without adding hard import-time overhead or breaking existing providers.

## Backward Compatibility

Zero breaking changes to `in_memory`, `shelve`, or `db` checkpointers; `redis` is activated strictly opt-in via `CheckpointerConfig(type="redis", conf=...)` or explicit store instantiation.

## Test Output

```text
pytest docs/upstream_prs/agent-core-3359/test_redis_kv_store_and_factory.py ecosystem_assets/openjiuwen-plugin-redis-checkpointer/tests/test_redis_kv_store.py -v
2 passed
```
