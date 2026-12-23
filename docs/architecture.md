# 蜂桥 BeeBridge 4.0 系统架构设计（`docs/architecture.md`）

> **开源与组件隔离合规声明**：本项目源码基于 **Apache-2.0** 协议开源。对接目标之一 Dolibarr ERP（**GPL-3.0**）严格作为外部独立 Docker 容器运行，仅通过 HTTP 页面与 Playwright 浏览器协议进行无侵入交互，**零行 GPL 代码并入本仓库**；文中测试凭证与税号均为脱敏合成测试数据（Synthetic Fixtures）。

---

## 一、五层全景架构图（Pan-Architecture）

```mermaid
flowchart TD
    UI["BeeBridge Studio 4.0 控制面 (:8100)<br/>6节点蜂巢 · 7帧Time-Travel · 双视口 · openJiuwen生态遥测"]
    AUTH["零死角鉴权、Prometheus & 分布式状态<br/>X-API-Key (401) · WS (4401) · GET /metrics · Redis Lua 限流 & SET NX PX 锁"]
    MCP["FastMCP 虚拟网关 (:8120 · stdio/streamable-http)<br/>beebridge profile-init 自动探测 + TargetSystemProfile + CredentialVault"]

    subgraph SWARM["openJiuwen 0.1.21 / JiuwenSwarm 六角色原生协同层"]
        direction TB
        INFRA["SwarmflowInfra · ConcurrencyGovernor (WorkflowAdmission) · BudgetLedger"]
        MSG["InProcessMessager P2P + PubSub（node_id 按 run_id 强隔离 <role>@<run_id>）"]
        ROLES["leader → guardian → runner ⇄ scout → weaver → runner → auditor"]
        INFRA --- MSG --- ROLES
    end

    subgraph CORE["openJiuwen Core 状态、进化与安全护栏"]
        TIER1["Tier-1 JIT 确定性回放 (0 Token) · loop-keyed BrowserSemaphore"]
        CONCH["Conch 断网影子孪生 (ShadowTwinSandbox · outbound_writes=0 · 3/3 形式化门禁)"]
        CP["PersistenceCheckpointer + Redis 7 BaseKVStore + GraphInterrupt (HITL)"]
        MEM["EvolutionStore (.skill.zip) + ExternalMemoryRail (Vault 凭据脱敏)"]
    end

    subgraph TARGETS["真实双异构无 API 目标系统 & 代理故障注入层"]
        PROXY["PlaywrightChaosInterceptor · F01-F12 (含 F12 :8102 代理层真篡改)"]
        DOLI1["Dolibarr ERP 24.0.3 (:8101 · GPL-3.0 隔离容器)"]
        DOLI2["Dolibarr Treasury 24.0.3 (:8102 · GPL-3.0 隔离容器)"]
        EXP["Legacy Expense Portal (:8104 · SSR HTML + SQLite migrations/001_init.sql)"]
        ORACLE["MariaDB 10.11 Ground-Truth Oracle (:33060, 仅测试与 ChaosBench 核验)"]
    end

    UI --> AUTH --> SWARM
    MCP --> SWARM
    SWARM --> TIER1 & CONCH & CP & MEM
    TIER1 --> PROXY --> DOLI1 & DOLI2 & EXP
    DOLI1 -.-> ORACLE
    DOLI2 -.-> ORACLE
```

---

## 二、六角色 `InProcessMessager` P2P 协同与断网自愈时序图

```mermaid
sequenceDiagram
    autonumber
    participant Client as Studio / FastMCP / ChaosBench
    participant Leader as leader@run
    participant Guardian as guardian@run
    participant Runner as runner@run
    participant Scout as scout@run
    participant Weaver as weaver@run (qwen3-vl-plus)
    participant Auditor as auditor@run

    Client->>Leader: execute_order(payload, profile_id) + IdempotencyLock
    Leader->>Guardian: P2P TASK_PLANNED (BudgetLedger + WorkflowAdmission)
    alt amount >= 50,000 或命中 F10 验证码风险
        Guardian->>Client: GraphInterrupt 持久化至 Redis 7 BaseKVStore (100% 跨重启恢复)
        Client-->>Guardian: 人工审批 approve(interrupt_id)
    end
    Guardian->>Runner: P2P POLICY_CLEARED
    Runner->>Runner: Tier1CompiledExecutor (0 Token 热路径)
    alt 发生页面漂移 / Canvas 按钮 / DOM 异常 (F01-F09)
        Runner--xRunner: 先关闭 live browser 释放 Semaphore，防止巢内死锁
        Runner->>Scout: P2P FAULT_DETECTED (sanitized DOM + traceback)
        Scout->>Weaver: P2P DIAGNOSIS_READY
        Note over Weaver: 启动 Conch ShadowTwinSandbox<br/>page.route("**/*") 阻断一切外发 (outbound_writes == 0)
        Weaver->>Weaver: SoM 红框标注 + qwen3-vl-plus 修复 + 3/3 边界单据不变量验证
        Weaver->>Runner: P2P PATCH_VERIFIED (JIT 回编译技能升版 .skill.zip)
        Runner->>Runner: 生产重放唯一一次落账
    end
    Runner->>Auditor: P2P EXECUTION_SUCCEEDED
    Note over Auditor: DB_ORACLE_MODE=false 时纯 Playwright UI 双向核对
    opt 发现跨库不一致 (F11 HTTP 500 / F12 代理篡改)
        Auditor->>Auditor: UI Saga 逆序作废 (VOIDED) -> 确保 0 脏账
    end
    Auditor->>Leader: AuditBundle (SHA-256 哈希链) -> COMPLETED / COMPENSATED
```

---

## 三、关键边界与零盲区安全设计

1. **三端主链唯一收口**：`apps/ops_console/backend/api.py` + `routers/{approvals,profiles,scenarios,telemetry}.py`（控制台剧本 A/B/C 与派单）、`packages/openjiuwen_legacy_mcp/mcp_server.py`（FastMCP `erp.create_voucher`）与 `benchmarks/legacyui_chaosbench/run_bench.py` 三端共享同一个 `BeeBridgeSwarmOrchestrator`，前端蜂巢节点状态 100% 源自真实 `InProcessMessager` `swarm_handoff` 广播；AST 测试强制约束 `packages/` 零反向导入 `apps/`，且全过程通过 `logging_config.py` 注入 `X-Trace-Id` 结构化 JSON 日志。
2. **每运行实例总线隔离（`node_id = f"{role}@{run_id}"`）**：消除了 `openjiuwen.agent_teams.InProcessMessager` 进程全局 `_Bus` 在并发场景下按裸角色名覆盖 DirectMessage Handler 的隐患，在 30 分钟（`1821.84s`）无末尾重置并发压测中实现 `1,082/1,082` 请求 0 错误与全表双库（`466/466`）对称。
3. **死锁免疫与零泄漏并发池**：`get_browser_semaphore("live" | "twin")` 严格分离执行视口与孪生视口信号量配额，并在 `_runner_p2p` 移交至 `auditor`/`guardian` 前主动释放 `live` 浏览器实例，确保冷却后活跃 Chromium 数始终归 `0`。
4. **控制面零死角鉴权 + 分布式状态 + Prometheus `/metrics`**：除 `GET /api/health` 与 `GET /metrics` 外，全部读写 API 校验 `X-API-Key` / `Authorization: Bearer`（未授权 `401`），`WS /ws/events` 拒绝未授权握手（`4401`）；审批放行强制校验独立 `OPS_APPROVER_API_KEY`（同权操作密钥返回 `403 MAKER_CHECKER_FORBIDDEN`）与 `HITL_APPROVAL_TTL_SEC` 过期拦截（`410`）；`packages/openjiuwen_legacy_mcp/distributed_state.py` 提供 Redis Lua 滑动窗口限流、`SET NX PX` 幂等锁（冲突返回 `409 IDEMPOTENCY_CONFLICT`）及 Redis Pub/Sub 事件总线，离线自动降级为内存实现；`GET /metrics` 导出 `beebridge_requests_total`、`beebridge_request_duration_seconds`、`beebridge_browser_pool_active`、`beebridge_self_heal_total`、`beebridge_hitl_approvals_total`。
5. **Windows 原生桌面与零配置全自动引擎**：`packages/openjiuwen_legacy_mcp/desktop_adapter.py`、`packages/openjiuwen_legacy_mcp/desktop_auto_agent.py` 与 `packages/openjiuwen_legacy_mcp/systemview_controller.py` 实现 Win32 / VB6 `ThunderRT6*` 与自绘 `GDI` 控件的 `GetMenu` 全菜单树发现、邻近标签自动配对、`PrintWindow` 冻帧孪生、3/3 形式化边界检验、高危数值/破坏性命令 HITL 拦截及 64 位安全 `WM_SETTEXT` / `WM_GETTEXT` / `PostMessageW(BM_CLICK)` 闭环操控，对外注册 `desktop.*` FastMCP 工具、`beebridge desktop-auto` 等 CLI 及 `apps/ops_console/backend/routers/desktop.py` HTTP REST 路由。
