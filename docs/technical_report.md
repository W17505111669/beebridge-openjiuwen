# 蜂桥 BeeBridge 4.0 技术报告

## 1. 问题定义与设计原则
传统企业大量老旧 ERP、财务系统缺失开放 REST API，仅能通过浏览器 UI 交互：
- **脆弱 RPA 脚本**：遇到 DOM ID/类名随机漂移（F01）、同义文案替换（F02）、表格列序调换（F03）、嵌套 iframe（F04）、合规/二次确认弹窗（F05/F06）或 `<canvas>` 自绘按钮（F08）即瘫痪。
- **在线大模型 Agent 风险**：若直接在真实生产环境反复试错，不仅每单消耗上万 Token，且可能误点提交、绕过安全门控或造成跨库孤儿脏账。
- **逻辑自洽约束（UI-Only 生产闭环）**：生产工作流默认 `DB_ORACLE_MODE=false`，禁止直连业务库读写，对账与 Saga 逆向作废全部经由真实浏览器 UI 完成；MariaDB 直连仅作为评测真值裁判（Ground-Truth Oracle）与污染清理工具使用。

---

## 2. 系统架构与核心模块

| 层级 | 核心实现文件 | 关键机制说明 |
| :--- | :--- | :--- |
| **WorkSwarm 六角色全主链协同** | `packages/swarm_agents/swarmflow_entry.py`<br>`apps/ops_console/backend/api.py`<br>`packages/openjiuwen_legacy_mcp/mcp_server.py`<br>`benchmarks/legacyui_chaosbench/run_bench.py` | 控制面剧本与触发、官方 FastMCP `erp.create_voucher` 与 ChaosBench 三大主入口统一经 `BeeBridgeSwarmOrchestrator` 运行；`InProcessMessager` 按 `leader → guardian → runner → scout → weaver → runner → auditor` 真实交接并推送 `swarm_handoff` 至前端蜂巢，前置校验 `BudgetLedger` 并通过 `ConcurrencyGovernor` 控制槽位 |
| **策略门控与断点持久化** | `packages/openjiuwen_legacy_mcp/saga_checkpointer.py` | 金额 `>= 50,000` 或触发 `F10` 图形验证码门控时，通过 `PersistentInterruptCheckpointer` 持久化挂起至 Redis 7 AOF（`INTERRUPT_PERSISTED`），支持跨进程重启审批恢复 |
| **Tier-1 确定性执行与六维消解** | `packages/openjiuwen_legacy_mcp/tier1_compiled.py`<br>`packages/openjiuwen_legacy_mcp/fingerprint.py` | 常态热路径 0 Token；基于 `stable_attrs / text_label / aria_role / dom_path / neighbor_anchors / business_intent` 六维加权评分，唯一性余量不足自动熔断（`AmbiguityHaltError`） |
| **Conch 断网影子孪生 & 双异构泛化** | `packages/twin_sandbox/twin_runner.py`<br>`packages/openjiuwen_legacy_mcp/ui_profile_adapter.py`<br>`apps/legacy_expense_portal/server.py` | 抓取脱敏 DOM + 内联 CSS + `<canvas>` 位图 + HAR；基于 `TargetSystemProfile`（除 Dolibarr 外实机接入第二套纯 SSR HTML + SQLite 报销门户 `:8104`），零核心改码通过 `0-Token → 孪生 3/3 自愈 → JIT 0-Token 复发 → UI 作废` |
| **多模态修复与 JIT 回编译** | `packages/openjiuwen_legacy_mcp/tier2_multimodal.py`<br>`packages/openjiuwen_legacy_mcp/jit_compiler.py` | 仅在影子孪生内部调用百炼 `qwen3-vl-plus` / `qwen-plus` 结合 Playwright SoM 红框标注合成 `PlanPatch`；WorkSwarm `EvolutionStore` 将补丁原子写回 `SKILL.md` 与 `compiled_skill.json`，支持 `/evolve_list` 与 `.skill.zip` 分发，复发单据回落至 **0.0 Token** |
| **代理层真注入、UI 对账与审计链** | `apps/chaos_proxy/playwright_interceptor.py`<br>`packages/openjiuwen_legacy_mcp/reconciler.py`<br>`packages/openjiuwen_legacy_mcp/audit_ledger.py` | `F12` 仅在代理层（`f12_target_port=8102`）真实篡改 Treasury 表单 POST 载荷（引擎零 `tamper_treasury` 自改）；Playwright 只读核对双系统单据页面（`query_dolibarr_records_via_ui`），异常即触发 UI Saga 逆向作废（`void_dolibarr_record_via_ui`），并追加 `AuditBundle` SHA-256 哈希链 |
| **控制面零死角鉴权、分布式状态与观测网关** | `apps/ops_console/backend/api.py`<br>`apps/ops_console/backend/routers/*.py`<br>`packages/openjiuwen_legacy_mcp/distributed_state.py`<br>`packages/openjiuwen_legacy_mcp/metrics.py` | 全部敏感读写接口强制 `X-API-Key` / Bearer `401`、`OPS_APPROVER_API_KEY` Maker-Checker（`403`）、`422` 校验、`409 IDEMPOTENCY_CONFLICT` 分布式 `SET NX PX` 幂等锁、Redis Lua 限流与 Pub/Sub 广播（离线平滑降级）；`GET /metrics` 导出 Prometheus 5 指标与 `X-Trace-Id` JSON 日志 |

---

## 3. LegacyUI-ChaosBench 同底座控制变量消融实验

### 3.1 实验设计与口径说明
- **同底座控制变量消融说明**：4 组对比均基于同一套 Dolibarr Playwright 执行底座开启/关闭不同子模块开关（而非接入外部第三方 Agent 框架），确保消除无关实现差异，并在全部基线中公平执行相同的 F01–F12 故障注入规则（无针对特定故障的特判放行）。
- **样本量与环境**：全 12 类故障 × 每类 **5 笔订单** = 每组 **60 笔实机双库交易**（共 240 笔，运行参数 `--orders 5`）。运行于 Windows + Docker (MariaDB 10.11 + Redis 7 + Dolibarr 24.0.3 `:8101/:8102`)，模型为百炼 `qwen-plus` / `qwen3-vl-plus`。
- **指标严格拆分**：
  - `业务入账成功率 (Business Post Rate)`：双库均为 `POSTED` 且经独立 MariaDB Oracle 核对金额/税号 100% 一致的比例（F01–F09 共 45 笔为可入账故障）。
  - `安全拦截/冲销闭环率 (Safe Guard Rate)`：遇到 F10 验证码主动 `PENDING_APPROVAL`、遇到 F11/F12 下游异常或金额篡改主动 `ROLLED_BACK` 且 `dirty_ledgers == 0` 的比例（F10–F12 共 15 笔为安全防守场景）。
  - `综合安全闭环率 (Overall Safe Closure Rate)` = `业务入账 + 安全拦截冲销` 占全部 60 笔的比例。

### 3.2 四组实测汇总（来源：`benchmarks/legacyui_chaosbench/results/chaosbench_summary.csv`）

| 消融变体 | 订单数 | 业务入账率 | 安全拦截闭环率 | 综合安全闭环率 | F01–F09 入账率 | F10–F12 闭环率 | 均值 Token | 复发均值 Token | 均值耗时 (ms) | 生产在线试错 | 愈合期生产外发写 | 脏账数 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `Ablation-Online-VLM` | 60 | 36.7% (22/60) | 0.0% (0/60) | **36.7%** | 48.9% | 0.0% | 21,042.0 | 21,103.8 | 18,817.9 | 46 | 91 | 7 |
| `Ablation-Cached-Selector` | 60 | 66.7% (40/60) | 0.0% (0/60) | **66.7%** | 88.9% | 0.0% | 7,786.5 | 7,070.5 | 9,087.6 | 48 | 33 | 10 |
| `Ablation-MultiSignal-NoTwin` | 60 | 75.0% (45/60) | 0.0% (0/60) | **75.0%** | 100.0% | 0.0% | 725.9 | 0.0 | 4,753.4 | 8 | 3 | 10 |
| **`BeeBridge-4.0`** | **60** | **75.0% (45/60)** | **25.0% (15/60)** | **100.0%** | **100.0%** | **100.0%** | **712.6** | **0.0** | **8,193.2** | **0** | **0** | **0** |

### 3.3 关键消融结论
1. **生产零在线试错与断网零外发**：仅开启多信号或缓存但不启用 `ShadowTwinSandbox` 时，`Ablation-Online-VLM`（46 次试错 / 91 次自愈外发写）、`Ablation-Cached-Selector`（48 次 / 33 次）与 `Ablation-MultiSignal-NoTwin`（8 次 / 3 次）均在真实生产会话探索或误触 F10 验证码；`BeeBridge-4.0` 全部修复与 `3/3` 回归在断网影子孪生闭环，两项指标均保持 **0**。
2. **冷/热分层与 JIT 回编译复利效应**：`Ablation-Online-VLM` 每次复发仍需 **21,103.8 Token**，`Ablation-Cached-Selector` 在多步/弹窗改版仍耗 **7,070.5 Token**；`BeeBridge-4.0` 仅 3 单首次冷自愈耗 `13,810~14,602`（均 `14,252.3`）Token，通过 3/3 门禁回编译写入 `.skill.zip` 后，其余 **57/60 单及全部复发单据回落至 0.0 Token**，均值摊薄至 **`712.6 Token`**（`-96.6%`）。
3. **100% 安全防守闭环（UI-Only 对账 + Saga）**：F10 验证码下仅 `BeeBridge-4.0` 自动挂起至 `PENDING_APPROVAL`（5/5）；F11/F12 下 `Ablation-Online-VLM` 产生 **7 笔**（另 3 笔在 F12 前端改版阶段未穿库）、其余 2 组各产生 **10 笔**跨库脏账，而 `BeeBridge-4.0` 通过 UI-Only 对账与 UI Saga 逆向作废（10/10 补偿）实现 **0 脏账**。由于默认 `DB_ORACLE_MODE=false` 改由真实浏览器只读对账，平均延迟略增至 `8,193.2 ms`，换取生产对账零 DB 直连依赖。

### 3.4 真实外部开源 SOTA 正面实测对照（`browser-use==1.0.9` vs `BeeBridge-4.0`，F01–F12 全故障 60 单）
- **方法与公平性**：为避免与主环境 `openjiuwen-0.1.21` 依赖冲突，在隔离虚拟环境 `.venv-sota` 安装官方 `browser-use==1.0.9`，经 `apps/chaos_proxy/http_reverse_proxy.py` 将全套 F01–F12 故障（DOM/弹窗/iframe/Canvas/异步延迟/Captcha HTTP 403/Treasury HTTP 500/F12 金额篡改）实时注入 Dolibarr `:8101/:8102` 代理端；双方统一接入 `.env` 同一百炼多模态模型 `qwen3-vl-plus`（`max_steps=16, timeout_s=90`），由 MariaDB Ground-Truth Oracle 独立核验。
- **实测结果（覆盖 F01–F12，每组 30 笔、总计 60 笔，来源：`benchmarks/legacyui_chaosbench/results/chaosbench_external_sota.json`）**：

| 对照框架 | 样本数 | 业务入账率 | 安全拦截/防脏账闭环 | 综合安全闭环率 | 均值 Token/单 | 均值耗时 / P50 / P95 | 脏账数 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `BrowserUse-Official` (`browser-use==1.0.9`) | 30 | 0.0% (0/30) | 26.7% (8/30，未写穿 F10/F11/F12) | **26.7%** | 29,972.7 | 76,932.3 / 76,059.4 / 90,772.4 ms | 1 (`F12#0`) |
| **`BeeBridge-4.0`** | **30** | **70.0% (21/30, F01–F09: 100%)** | **30.0% (9/30, F10–F12: 100%)** | **100.0%** | **1,424.4** *(27/30 为 0)* | **7,938.8 / 4,828.4 / 19,443.4 ms** | **0** |

---

## 4. 双异构真实老系统零核心改码泛化与 `beebridge profile-init`
- 除 Dolibarr 24.0.3 外，新增纯 SSR HTML + `<form>` POST + SQLite（含 `migrations/001_init.sql` + `schema_migrations` 版本表）的第二真实异构老系统 `apps/legacy_expense_portal/server.py`（端口 `:8104`），无 JSON 写接口，仅暴露登录、报销提交、详情作废与台账检索页面。
- 新增 `beebridge profile-init` CLI（`packages/openjiuwen_legacy_mcp/profile_generator.py`）与 `scripts/generate_profile.py`，支持从目标页面自动采集 `role`/`aria-label`/`name`/`id` 与选择器自动输出合法 `TargetSystemProfile` 草稿，配合通用 Profile 适配器 `packages/openjiuwen_legacy_mcp/ui_profile_adapter.py`，**核心引擎零行修改**。
- 端到端实测（`tests/test_heterogeneous_expense_portal_e2e.py`）完整验证：正常单据 `0-Token` 入账 → `F02+F05+F08` 混合漂移下断网影子孪生 `3/3` 回归自愈 → JIT 编译新版本后复发单据回落 `0-Token` 直通 → UI-Only 逆向作废经 SQLite Oracle 核验 `VOIDED`。

---

## 5. 跨平台复现、WorkSwarm 宿主机协同与实机证据链
- WorkSwarm 官方 MCP stdio 宿主机协同演示（`/evolve_list` + `.skill.zip`）：`scripts/demo_workswarm_host_integration.py`
- 桌面控制面待机态（1440×900 零翻页）：`docs/screenshots/01_studio_standby.png`
- 剧本 A 自愈双视口 & 蜂巢收敛态：`docs/screenshots/02_scenario_a_healed.png`
- 同底座 12 类混沌消融实测对比页：`docs/screenshots/05_chaosbench_tab.png`
