# openjiuwen-plugin-redis-checkpointer

Production **Redis 7 `BaseKVStore` & `CheckpointerFactory("redis")`** plugin for `openJiuwen agent-core`.

Fills the missing distributed Redis persistence layer in `agent-core` so `PersistenceCheckpointer` and HITL `GraphInterrupt` checkpoints survive full worker restarts.

## Installation

```bash
pip install -e ./ecosystem_assets/openjiuwen-plugin-redis-checkpointer
```

## Capabilities

- Implements all `BaseKVStore` abstract methods: `set`, `get`, `exists`, `delete`, `exclusive_set`, `mget`, `batch_delete`, `get_by_prefix`, `delete_by_prefix`, and `pipeline()`.
- Binary-safe prefix tagging (`s:` for UTF-8 strings, `b:` for raw bytes) with per-instance `namespace` isolation.
- Atomic distributed locking (`SET NX EX`) via `exclusive_set`.
- Automatic registration under `CheckpointerFactory.register("redis")`.

## Verification

```bash
python ecosystem_assets/openjiuwen-plugin-redis-checkpointer/examples/hitl_restart_recovery_demo.py
pytest ecosystem_assets/openjiuwen-plugin-redis-checkpointer/tests -v
```
