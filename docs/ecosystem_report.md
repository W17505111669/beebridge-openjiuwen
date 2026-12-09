# 蜂桥 BeeBridge 4.0 · openJiuwen 生态深度使用与社区反哺报告（`docs/ecosystem_report.md`）

> **核心定位**：蜂桥 BeeBridge 4.0（`beebridge-openjiuwen`）全面基于 **`openjiuwen==0.1.21`** 核心架构与 **`openjiuwen.agent_teams`（JiuwenSwarm）** 多智能体底座构建，并将通用能力彻底剥离业务耦合，反向沉淀为 **4 个可独立安装复用的 openJiuwen Agentic Hub 生态资产** 与 **3 份直指 `openJiuwen` 上游痛点的上游 Issue（Patch/RFC 提案，附完整 Unified Diff 与回归测试）**。

---

## 一、深度使用 openJiuwen 核心能力清单（实仓真实调用点）

| 生态组件 | `openjiuwen` 模块路径 | BeeBridge 4.0 真实调用与核心作用 | 源码落地位置 |
| :--- | :--- | :--- | :--- |
| **多智能体拓扑契约** | `openjiuwen.agent_teams` (`TeamSpec`, `TeamMemberSpec`, `TeamRole`) | 声明 `leader/scout/weaver/runner/guardian/auditor` 六角色协同规范与权限边界 | `packages/swarm_agents/swarmflow_entry.py` |
| **全链路 P2P/PubSub 总线** | `openjiuwen.agent_teams` (`InProcessMessager`, `MessagerTransportConfig`, `EventMessage`) | 三大主入口唯一收口，采用 `<role>@<run_id>` 按运行隔离全局 `_Bus`，驱动前端六边形蜂巢状态变化 | `packages/swarm_agents/swarmflow_entry.py` |
| **并发准入与预算熔断** | `ConcurrencyGovernor`, `WorkflowAdmission`, `BudgetLedger`, `SwarmflowInfra` | 运行前准入限流，每角色耗费实时记账，预算耗尽前精确阻断防死循环烧钱 | `packages/swarm_agents/swarmflow_entry.py` |
| **持久断点与 HITL 挂起** | `BaseKVStore`, `CheckpointerFactory`, `PersistenceCheckpointer`, `GraphInterrupt`, `Interrupt` | 将高额/验证码风险挂起至 Redis 7 AOF，服务重启后 **100%** 恢复待签批任务 | `packages/openjiuwen_legacy_mcp/saga_checkpointer.py` |
| **技能自进化与回编译** | `JITSkillCompiler`, `EvolutionStore`, `SkillUseRail` | 将断网孪生验证通过的补丁热编译回 `.skill.zip` 与 `SKILL.md`，复发故障实现 **0.0 Token** 执行 | `packages/openjiuwen_legacy_mcp/jit_compiler.py` |
| **外部记忆与凭据脱敏** | `ExternalMemoryRail`, `MemoryProvider`, `CredentialVault` | 自动洗白 DOM/HAR 快照敏感口令，保障 **0** 明文泄漏并沉淀异构恢复经验 | `packages/openjiuwen_legacy_mcp/audit_ledger.py` + `packages/openjiuwen_legacy_mcp/credential_vault.py` + `packages/openjiuwen_legacy_mcp/sanitizer.py` |
| **MCP 标准化工具暴露** | `mcp.server.fastmcp.FastMCP` | 以 `stdio` / `streamable-http`（`:8120`）零代码虚拟化异构老系统幂等操作接口 | `packages/openjiuwen_legacy_mcp/mcp_server.py` |

控制台内建 **「openJiuwen 生态遥测（Ecosystem Telemetry）」** 实时视图（`GET /api/ecosystem/telemetry`，截图 `docs/screenshots/07_ecosystem_telemetry.png`），直接透传上述 6 大生态组件实时健康指标。

---

## 二、量化前后收益对比（Before vs. After，数据全量源自实测日志）

> 计算脚本：`benchmarks/legacyui_chaosbench/generate_ecosystem_impact.py` · 原始证据：`benchmarks/legacyui_chaosbench/results/ecosystem_impact_report.json`

| 评测维度 | 无生态护栏基线 / 对比方案 | BeeBridge 4.0（搭载 openJiuwen 全栈生态） | 量化收益 |
| :--- | :--- | :--- | :--- |
| **同底座复发异常 Token 成本** | `Ablation-Online-VLM` 每次复发 `21,103.8 tok/单` | 经 `EvolutionStore` 回编译后降至 **`0.0 tok/单`** | **降低 `100.0%`**（均值 `-96.6%`：`21,042.0` → `712.6`） |
| **真实外部 SOTA 正面对照** (`browser-use 1.0.9`, **F01–F12 共 60 单**) | `26.7%` (`8/30`) 安全闭环 / `29,972.7 tok` / `76,932.3 ms` (`P95 90,772.4`) / **`1` 脏账** | **`100.0%`** (`30/30`) 安全闭环 / **`1,424.4 tok`** / **`7,938.8 ms`** (`P95 19,443.4`) / **`0` 脏账** | 闭环 **`+73.3 pp`** · Token **`-95.2%`** · **`9.7×` 提速** |
| **HITL 跨进程重启断点恢复** | 默认内存 Checkpointer `0.0%`（重启即丢） | `RedisKVStore` (`BaseKVStore`) + Redis 7 AOF **`100.0%`** | **`0% → 100%`** 金融级耐久恢复 |
| **跨库脏账与生产零试错保护** | 无孪生基线 `11.7%~16.7%` 脏账（`7~10/60`）与 `3–91` 次外发试错 | Conch 沙箱 3/3 门禁 + UI Saga 冲销 **`0.0%` 脏账 / `0` 试错** | **彻底消除脏账与生产盲试** |
| **并发长稳压测** (`1821.84s`, 30 min) | 未隔离全局总线易受句柄碰撞及 Playwright 泄漏 | `<role>@<run_id>` 隔离 + `BrowserSemaphore` **`1,082/1,082` (`0` 错)** | 冷却残余 Chromium = **`0`**，无清理直查双库 `466/466` 对称 |
| **异构新系统 MCP 接入成本** | 传统手工编写每个 MCP 适配服务（数百行胶水代码） | 通过 `beebridge profile-init`（`packages/openjiuwen_legacy_mcp/profile_generator.py`）自动探测 DOM 生成 `18~34` 行 JSON Profile 热载 | **零核心改码，分钟级通用接入** |

---

## 三、沉淀至 openJiuwen Agentic Hub 的 4 个可复用通用生态资产（`ecosystem_assets/`，见开源代码仓）

> 全部 4 个资产已通过 **0 Dolibarr 耦合静态扫描**（`grep -ri dolibarr ecosystem_assets` 命中 = `0`）与 **7/7 自动化测试及 4 个独立 Example 实跑验证**。

| # | 资产包名称 | 资产类型 | 核心通用能力 | 独立验证与运行命令（代码仓目录：`ecosystem_assets/`） |
| :-: | :--- | :--- | :--- | :--- |
| **1** | `openjiuwen-connector-legacy-mcp` | **连接器 Connector** | 将任意遗留 Web 系统 `LegacySystemProfile` 零代码转换为幂等 `FastMCP` 工具，支持不透明凭据句柄与响应红线脱敏 | `pytest ecosystem_assets/openjiuwen-connector-legacy-mcp -v`<br/>`python ecosystem_assets/openjiuwen-connector-legacy-mcp/examples/quickstart_mcp_client.py` |
| **2** | `openjiuwen-plugin-redis-checkpointer` | **核心插件 Plugin** | 完整实现 `openjiuwen` 核心缺失的 10 接口异步 `BaseKVStore`（Redis `s:`/`b:` 类型安全编码、`SCAN` 前缀检索、`SET NX EX` 互斥锁）并注册 `@CheckpointerFactory.register("redis")` | `pytest ecosystem_assets/openjiuwen-plugin-redis-checkpointer -v`<br/>`python ecosystem_assets/openjiuwen-plugin-redis-checkpointer/examples/hitl_restart_recovery_demo.py` |
| **3** | `openjiuwen-plugin-conch-shadow-twin` | **安全护栏插件 Plugin** | `ConchShadowTwinSandbox` + 敏感凭据清洗器 + Playwright `route()` 全量写流量本地拦截 + SoM 红框标注器，强约束 `outbound_prod_calls == 0` | `pytest ecosystem_assets/openjiuwen-plugin-conch-shadow-twin -v`<br/>`python ecosystem_assets/openjiuwen-plugin-conch-shadow-twin/examples/offline_twin_verify_demo.py` |
| **4** | `openjiuwen-swarmskill-self-healing-ops` | **SwarmSkill 专家团** | 封装通用六角色拓扑（`team_spec.yaml`）、P2P 交接协议、`BudgetLedger` 策略与自带 `.skill.zip` 打包器，开箱复用 `<role>@<run_id>` 隔离运行器 | `pytest ecosystem_assets/openjiuwen-swarmskill-self-healing-ops -v`<br/>`python ecosystem_assets/openjiuwen-swarmskill-self-healing-ops/examples/run_expert_team.py` |

---

## 四、向 openJiuwen 社区反哺的 3 份上游 Issue（Patch/RFC 提案，提交包目录 `ecosystem/contributions/`；代码仓目录 `docs/community_contributions/`）

1. **上游 Issue（Bugfix 补丁提案）— 修复 `openjiuwen` 默认日志写入 `sys.stdout` 导致 MCP `stdio` JSON-RPC 帧崩溃**
   - **上游精准定位**：`openjiuwen/core/common/logging/default/default_impl.py:L350`（`logging.StreamHandler(stream=sys.stdout)`）与 `loguru/constant.py:L15`（`"target": "stdout"`）。
   - **贡献材料**：最小 10 行复现脚本、开关默认值改向 `sys.stderr` 的 Unified Diff 补丁与 pytest 回归测试（已提交至官方仓库，待维护者评审）。
   - **本地文档**：[01_bugfix_pr_mcp_stdio_stdout_pollution.md](community_contributions/01_bugfix_pr_mcp_stdio_stdout_pollution.md) · **上游 Issue URL**：[https://github.com/openJiuwen-ai/agent-core/issues/3358](https://github.com/openJiuwen-ai/agent-core/issues/3358)（GitCode 镜像：`https://gitcode.com/openJiuwen/agent-core`）
2. **上游 Issue（Feature 补丁提案）— 为 `openjiuwen.core` 补齐生产级异步 `RedisKVStore(BaseKVStore)` 与 `CheckpointerFactory.register("redis")`**
   - **核心价值**：填补 `openjiuwen.core.session.checkpointer` 仅有内存/SQLite 而缺原生异步 Redis 持久化的生态空白，经跨重启实测 100% 恢复 `GraphInterrupt`（附完整 10 接口实现与回归单测，待维护者评审）。
   - **本地文档**：[02_feature_pr_redis_base_kv_store.md](community_contributions/02_feature_pr_redis_base_kv_store.md) · **上游 Issue URL**：[https://github.com/openJiuwen-ai/agent-core/issues/3359](https://github.com/openJiuwen-ai/agent-core/issues/3359)（GitCode 镜像：`https://gitcode.com/openJiuwen/agent-core`）
3. **上游 Issue（Feature RFC 提案）— 为 `JiuwenSwarm` 提议原生 `ShadowSandboxRail` 预执行断网自愈护栏规范**
   - **核心价值**：基于 BeeBridge 240 单同底座消融与 `browser-use 1.0.9` 正面对比数据，在 `SwarmflowInfra` 层沉淀 0-外发孪生接口协议，杜绝多智能体在线试错产生业务脏账。
   - **本地文档**：[03_feature_rfc_shadow_sandbox_rail.md](community_contributions/03_feature_rfc_shadow_sandbox_rail.md) · **上游 Issue URL**：[https://github.com/openJiuwen-ai/jiuwenswarm/issues/14405](https://github.com/openJiuwen-ai/jiuwenswarm/issues/14405)（GitCode 镜像：`https://gitcode.com/openJiuwen/jiuwenswarm`）

---

## 五、上游 PR 提交追踪表（待作者 Fork 提交后自动回填）

> 使用仓库脚本 `python scripts/verify_ecosystem_links.py --links submission_links.json --check-http --sync-report` 核验并自动回填真实 Open PR URL（绝不预先伪造链接）。

| 上游编号 | 目标仓库 | 补丁包目录（代码仓 `docs/`） | 当前追踪状态 | PR / RFC 链接占位 |
| :--- | :--- | :--- | :--- | :--- |
| **#3358** | `openJiuwen-ai/agent-core` | `docs/upstream_prs/agent-core-3358` | Open Issue 已受理，待提交 Open PR（补丁与单测已就绪） | Issue：[agent-core/issues/3358](https://github.com/openJiuwen-ai/agent-core/issues/3358)（PR URL 待回填） |
| **#3359** | `openJiuwen-ai/agent-core` | `docs/upstream_prs/agent-core-3359` | Open Issue 已受理，待提交 Open PR（补丁与单测已就绪） | Issue：[agent-core/issues/3359](https://github.com/openJiuwen-ai/agent-core/issues/3359)（PR URL 待回填） |
| **#14405** | `openJiuwen-ai/jiuwenswarm` | `docs/upstream_prs/jiuwenswarm-14405` | Architecture RFC Open 讨论中（附独立参考插件） | Issue：[jiuwenswarm/issues/14405](https://github.com/openJiuwen-ai/jiuwenswarm/issues/14405) |

上游标准化 PR 说明与补丁详见：`docs/upstream_prs/agent-core-3358/PR_DESCRIPTION.md`、`docs/upstream_prs/agent-core-3359/PR_DESCRIPTION.md`、`docs/upstream_prs/jiuwenswarm-14405/PR_DESCRIPTION.md`。

---

## 六、Agentic Hub 上架实链追踪表（发布清单见仓库文档）

> 全部 4 个资产均已包含 `README.md`、`pyproject.toml`、`manifest.json`、`LICENSE`（Apache-2.0）、示例与单测，并验证 `pip install -e .` 通过；详细上架字段与命令见代码仓 `docs/agentichub_publish_guide.md`。

| 资产名称（`ecosystem_assets/`） | 资产类型 | 就绪校验状态 | Agentic Hub 发布链接（`agentichub.openjiuwen.com`） |
| :--- | :--- | :--- | :--- |
| `openjiuwen-connector-legacy-mcp` | Connector | `pip install -e` + `pytest` PASS | 待人工上架后通过 `verify_ecosystem_links.py` 回填 |
| `openjiuwen-plugin-redis-checkpointer` | Plugin | `pip install -e` + `pytest` PASS | 待人工上架后通过 `verify_ecosystem_links.py` 回填 |
| `openjiuwen-plugin-conch-shadow-twin` | Plugin | `pip install -e` + `pytest` PASS | 待人工上架后通过 `verify_ecosystem_links.py` 回填 |
| `openjiuwen-swarmskill-self-healing-ops` | SwarmSkill | `pip install -e` + `pytest` PASS | 待人工上架后通过 `verify_ecosystem_links.py` 回填 |
