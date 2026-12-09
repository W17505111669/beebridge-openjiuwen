# Feature 提案：为 `openjiuwen.core` 补齐生产级异步 `RedisKVStore(BaseKVStore)` 与 `RedisCheckpointerProvider`

- **目标上游仓库**：`https://github.com/openJiuwen-ai/agent-core`（GitCode 镜像：`https://gitcode.com/openJiuwen/agent-core`）
- **Issue 追踪链接**：`https://github.com/openJiuwen-ai/agent-core/issues/3359`
- **建议标题**：`feat(store/checkpointer): 为 openjiuwen.core 新增生产级异步 RedisKVStore(BaseKVStore) 与 redis CheckpointerProvider`
- **独立复用生态包**：`ecosystem_assets/openjiuwen-plugin-redis-checkpointer/`

---

## 1. 背景与生态缺口

目前 `openjiuwen.core.session.checkpointer` 围绕 10 方法契约 `BaseKVStore` 提供了 `InMemoryCheckpointer` 与基于本地库/内存的 `PersistenceCheckpointer`，但**尚未内置生产级异步 Redis 后端实现**。因此，在触发 `GraphInterrupt` 人机协同（HITL）挂起后，一旦工作进程或容器发生重启，内存态断点即全部丢失（实测重启恢复率为 `0.0%`）。

---

## 2. 核心设计方案

### 2.1 异步 `RedisKVStore(BaseKVStore)`
- **类型安全线编码（`str` vs `bytes` 无损往返）**：统一为 UTF-8 字符串写入前缀 `b"s:"`，为二进制载荷写入前缀 `b"b:"`，确保 `get()` / `mget()` / `get_by_prefix()` 严格保持原始返回类型，彻底避免 `UnicodeDecodeError`。
- **完整实现 10 项 `BaseKVStore` 接口契约**：`set`、`get`、`exists`、`delete`、`exclusive_set`（`SET key val NX EX expiry`）、`mget`、`batch_delete`、`get_by_prefix`（非阻塞游标 `SCAN`）、`delete_by_prefix`（分批 `SCAN` + `DELETE`）及 `pipeline()`（`MULTI/EXEC`）。
- **严格命名空间隔离**：所有键统一附加 `namespace:key` 前缀，保障多租户线上服务与测试隔离在同一 Redis 实例中共存安全。

### 2.2 工厂注册 `RedisCheckpointerProvider(CheckpointerProvider)`
通过 `@CheckpointerFactory.register("redis")` 无缝接入官方工厂体系：

```python
@CheckpointerFactory.register("redis")
class RedisCheckpointerProvider(CheckpointerProvider):
    async def create(self, conf: dict) -> Checkpointer:
        redis_url = conf.get("redis_url") or os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
        namespace = conf.get("namespace", "openjiuwen:cp")
        return PersistenceCheckpointer(RedisKVStore(redis_url=redis_url, namespace=namespace))
```

*（注：在 `openjiuwen==0.1.21` 中 `PersistenceCheckpointer` 位于 `openjiuwen.core.session.checkpointer.persistence`。）*

---

## 3. 实测集成与长稳验证结果

| 验证指标 | 默认内存 Checkpointer | `RedisKVStore` + Redis 7 AOF（实测） |
| :--- | :---: | :---: |
| 跨进程重启后 HITL 断点恢复率 | `0.0%`（重启即丢） | **`100.0%`**（已在服务重启与示例脚本实测通过） |
| `BaseKVStore` 全量契约测试（`test_redis_kv_store.py`） | N/A | **100% 通过**（10 项接口全部覆盖） |
| 30 分钟双并发长稳压测（`1,082` 次请求 / `1821.84s`） | 跨重启未验证 | **`0` 错误，`155/155` 挂起+审批 HITL 周期全部安全闭环** |

---

## 4. 参考实现与一键复现命令

- 独立插件包：`ecosystem_assets/openjiuwen-plugin-redis-checkpointer/`
- 验证与演示命令：
  ```bash
  pytest ecosystem_assets/openjiuwen-plugin-redis-checkpointer/tests/test_redis_kv_store.py -v
  python ecosystem_assets/openjiuwen-plugin-redis-checkpointer/examples/hitl_restart_recovery_demo.py
  ```

---

## English Summary

`openjiuwen.core.session.checkpointer` defines the 10-method `BaseKVStore` contract, yet ships no production async Redis backend—causing `0%` survival of `GraphInterrupt` HITL checkpoints across process restarts. We provide a complete `RedisKVStore` (`b"s:"`/`b"b:"` wire framing, `SCAN` prefix ops, `SET NX EX` locking, `MULTI/EXEC` pipelines) plus `@CheckpointerFactory.register("redis")`, proven with `100%` crash-restart HITL recovery and `0` errors across a 30-minute (`1,082`-request) concurrent soak test.
