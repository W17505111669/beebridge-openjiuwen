# BeeBridge 4.0 系统设计文档（DESIGN.md）

## 1. 分层架构与依赖方向

```mermaid
flowchart LR
    UI["BeeBridge Studio / MCP Client"] --> API["apps/ops_console/backend/api.py + routers/"]
    API --> ENG["packages/openjiuwen_legacy_mcp/workflow_engine.py"]
    ENG --> T1["Tier1CompiledExecutor (0-Token 热路径)"]
    ENG --> T2["ShadowTwinSandbox + Tier2MultimodalHealer"]
    ENG --> CP["PersistentInterruptCheckpointer (Redis 7 AOF + TTL)"]
    ENG --> AUD["AuditLedger (SHA-256 哈希链) + UI Saga"]
```

- **单向依赖硬约束**：`apps/`（传输层与控制台）依赖 `packages/`（核心领域引擎与协议契约），禁止 `packages/` 反向导入 `apps/`，并由自动化 AST 测试强制守护。

## 2. 关键架构权衡（Trade-offs）

1. **预编译热路径（Tier-1）vs. 通用每步 VLM 探索**
   - *选择*：高频重复的企业遗留系统表单操作优先走声明式 `TargetSystemProfile` + 编译后的静态 Playwright 技能（稳态 `0 Token`），仅在 UI 漂移失败时唤起断网 `ShadowTwinSandbox` + VLM 自愈并 JIT 回编译。
   - *代价*：首次接入新系统需使用 `beebridge profile-init`（`packages/openjiuwen_legacy_mcp/profile_generator.py`）自动探测或声明 `18~34` 行 JSON Profile，换取生产零在线试错、复发单据 `0 Token` 与 `~9.7x` 加速（`30` 单/组 F01–F12 SOTA 实测）。
2. **可逆草稿 Saga 冲销 vs. 不可逆外部副作用前置 HITL**
   - *选择*：支持红冲/作废的业务单据（ERP 供应商草稿、报销单）在跨库对账失败时自动触发 UI Saga 逆向作废；涉及高额或不可逆真实划款时，通过 `PolicyEngine` 强制前置 `GraphInterrupt` 挂起，并强制 `OPS_APPROVER_API_KEY` Maker-Checker 角色分离与 `HITL_APPROVAL_TTL_SEC` 超时自动失效（`EXPIRED`）。
3. **Redis 优先分布式状态 + 单机内存优雅降级**
   - *实现*：`packages/openjiuwen_legacy_mcp/distributed_state.py` 抽象统一 Provider：当 `REDIS_URL` 可用时，启用 **Redis Lua 脚本滑动窗口限流**、**`SET NX PX` 分布式幂等锁**（并发冲突返回 `HTTP 409 IDEMPOTENCY_CONFLICT`）与 **Redis Pub/Sub** 跨副本事件通道（`apps/ops_console/backend/event_bus.py`）；无 Redis 时自动记录结构化告警日志并平滑降级至单机内存滑动窗口（2048 IP 上限）、内存细粒度幂等锁与 `asyncio.Semaphore(MAX_CONCURRENT_BROWSERS=2)`。30 分钟（`1821.84s`）`1,082` 请求实测 RSS 峰值 `376.18 MB`、冷却后 `373.72 MB`、`0` 残余 Chromium。
4. **可观测性与持久化迁移**
   - *Prometheus `/metrics`*：`packages/openjiuwen_legacy_mcp/metrics.py` 通过 `GET /metrics` 导出 `beebridge_requests_total`、`beebridge_request_duration_seconds`、`beebridge_browser_pool_active`、`beebridge_self_heal_total`、`beebridge_hitl_approvals_total`。
   - *SQLite Schema 版本化*：报销门户将 DDL 抽离至 `apps/legacy_expense_portal/migrations/001_init.sql` 并由 `schema_migrations` 表执行启动校验。

## 3. 性能与资源粗算（Capacity & Cost Model）

| 资源项 | 实测基线 | 硬上限 / 控制策略 |
|---|---|---|
| 单并发 Chromium 实例 RSS | `~140–160 MB` | `MAX_CONCURRENT_BROWSERS=2`（稳态总 RSS `< 380 MB`） |
| 文本/多模态自愈单次冷启动 Token | `~14,252 tok`（3 单均） | HTML 截断 `12,000` 字符、A11y/SoM 截断 `80` 项；回编译后复发 `0 tok` |
| LLM/VLM 网络容错 | 单次超时 `60s` | 最多 4 次指数退避 + Full Jitter（`0.5s`–`15s`） |
| 公网体验接口限流 | `12 req/min/IP` | `SlidingWindowRateLimiter` 触发 `HTTP 429` + `Retry-After` |
