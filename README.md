# 蜂桥 BeeBridge 4.0（`beebridge-openjiuwen`）

**Windows 4.1 桌面工作台** · [安装、模型配置、人工审批与验收范围](docs/windows-desktop.md) · [独立视觉联调](WINDOWS_VISION.md)

> **面向无 API 遗留系统的零试错自愈型可信 MCP 网关（2026 openJiuwen 智能体创新大赛决赛作品 · 参赛团队：`U一点难队`）**
>
> - **GitHub 开源代码仓地址**：[https://github.com/W17505111669/beebridge-openjiuwen](https://github.com/W17505111669/beebridge-openjiuwen)
> - **公网静态交互演练台（离线回放版）**：[https://w17505111669.github.io/beebridge-openjiuwen/](https://w17505111669.github.io/beebridge-openjiuwen/)（静态交互回放前端，覆盖 7 帧断网孪生回放/HITL 挂起/ChaosBench SOTA/openJiuwen 生态遥测；完整实时后端写库请按第 5 节执行 `docker compose up -d` 本地一键拉起）

> **开源与合规隔离声明**：本项目自研主控代码与通用生态资产均以 **Apache-2.0** 协议开源。验证对象之一 Dolibarr ERP 24.0.3（**GPL-3.0**）严格运行于独立隔离的 Docker 官方容器中，仅通过 HTTP 页面与 Playwright 浏览器协议进行无侵入交互，**零行 GPL 代码并入本仓库**；`apps/legacy_expense_portal` 为自研合成 SSR 靶机；所有预置账号、税号、流水均为脱敏测试夹具（Synthetic Fixtures）。

---

## 一、核心工程定位与四大架构突破

1. **全链路切入 openJiuwen / JiuwenSwarm 六角色原生协同**：`apps/ops_console/backend/api.py` + `routers/`（四域解耦控制面、双密钥 Maker-Checker、`X-Trace-Id` 结构化日志 + Prometheus `GET /metrics`、Redis Lua 限流与 `SET NX PX` 幂等锁/PubSub 优雅降级）、`packages/openjiuwen_legacy_mcp/mcp_server.py`（FastMCP）与 `benchmarks/legacyui_chaosbench/run_bench.py`（基准评估）三大主入口唯一收口 `BeeBridgeSwarmOrchestrator`，采用 `<role>@<run_id>` 按运行实例隔离 `InProcessMessager` 全局总线，`ConcurrencyGovernor` 并发准入与 `BudgetLedger` 预算熔断协同防护。
2. **Conch 断网影子数字孪生（0 生产试错）**：所有视觉/VLM 自愈探索均在 `ShadowTwinSandbox` 断网上下文（`context.route("**/*")` 硬拦截非 GET 写流量至本地 `ShadowWriteStub`，`outbound_prod_calls == 0`）结合 SoM 红框标注执行；补丁必须通过 **3/3 边界单据形式化回归门禁** 才 JIT 回编译至 `.skill.zip`，实现 **复发 0.0 Token**。
3. **金融级护栏：Redis 7 AOF `GraphInterrupt` + UI-Only 对账 Saga**：基于 `openjiuwen.core.foundation.store.base_kv_store.BaseKVStore` 自研异步 `RedisKVStore`，确保高额（`>= 50,000`）或 F10 验证码挂起后跨进程重启 **100%** 恢复；生产态严守 `DB_ORACLE_MODE=false` UI-Only 只读核对，遇代理层 `F12`（0.9× 篡改）或 `F11` HTTP 500 立即触发 UI Saga 逆序冲销（`VOIDED`）并封存 SHA-256 防篡改账本，全程 **0 脏账**。
4. **双异构真实老系统与 `beebridge profile-init` 自动接入**：除双容器 Dolibarr 外，已端到端打通自研异构 SSR HTML + `<form>` + SQLite（含 `migrations/001_init.sql` 版本化迁移）门户 **`Legacy Expense Portal (:8104)`**；提供 `beebridge profile-init` Playwright DOM 自动探测生成器（自动输出并校验 `TargetSystemProfile` JSON 草稿）及控制台 **Zero-Code Profile 导入弹窗**，分钟级扩展新系统 MCP 工具。

---

## 二、核心实测指标一览（全量源自基准与压测原始报告）

| 维度 / 对比对象 | 对照组 / 基线表现 | BeeBridge 4.0（实测表现） | 关键数据来源 |
| :--- | :--- | :--- | :--- |
| **vs 官方外部 SOTA `browser-use==1.0.9`**<br/>（`max_steps=16, timeout=90s`, `qwen3-vl-plus`, **F01–F12, 30 单/组 = 60 单**） | `26.7%` (`8/30`) 安全闭环 · `0.0%` 入账 · **`1` 脏账** (`F12#0`)<br/>均值 **`29,972.7 tok`** · `76,932.3 ms` (`P95 90,772.4 ms`) | **`100.0%`** (`30/30`) 安全闭环 · `70.0%` 入账 · **`0` 脏账**<br/>均值 **`1,424.4 tok`（`-95.2%`）** · **`7,938.8 ms`（`P95 19,443.4 ms`, `9.7×` 提速）** | `benchmarks/legacyui_chaosbench/results/chaosbench_external_sota.json`（见开源代码仓） |
| **vs 同底座控制变量 3 组消融**<br/>（12 类故障 × 5 单 × 4 变体 = 240 单） | 闭环 `36.7%~75.0%` · 脏账 **`11.7%~16.7%`** (`7~10/60`)<br/>愈合外发写 `3~91` 次 · 复发高达 `21,103.8 tok` | **`100.0%`** 安全闭环 · **`0` 脏账 (`0.0%`)**<br/>**`0` 愈合期生产外发写** · 均值 **`712.6 tok` (`-96.6%`)** · **复发 `0.0 tok`** | `benchmarks/legacyui_chaosbench/results/chaosbench_summary.csv`（见开源代码仓） |
| **并发长稳与资源零泄漏压测**<br/>（`1821.84s` 满 30 分钟混合压测，`156A+155B挂+155B批+154C+462读=1082`） | 并发浏览器句柄与全局总线冲突隐患 | **`1,082/1,082` 请求 0 错误（`0.0%`）** · 混合 P50 `441.07 ms`（全量只读 `n=462` P50 `67.77 ms` / 写剧本 `n=620` P50 `6,396.52 ms`）<br/>无末尾重置全表对账 `466/466` (`312/312 POSTED`) 对称 `True` · 冷却残余 Chromium **`0`** | [docs/soak_test_summary.md](docs/soak_test_summary.md) · [docs/soak_test_report.json](docs/soak_test_report.json) |
| **HITL 跨进程断点重启恢复** | 内存 Checkpointer 重启丢失 (`0.0%`) | `RedisKVStore` (`BaseKVStore`) + Redis 7 AOF **`100.0%`** | `benchmarks/legacyui_chaosbench/results/ecosystem_impact_report.json`（见开源代码仓） |

---

## 三、BeeBridge Studio 4.0 实机效果截图索引（`1440×900` 零滚动验证）

1. [01_studio_standby.png](docs/screenshots/01_studio_standby.png) — 控制台全景待命视图（`100vh` 三栏、6 角色蜂巢、双视口与公共演示门栏）
2. [02_scenario_a_healed.png](docs/screenshots/02_scenario_a_healed.png) — 剧本 A：F02+F08 Canvas 故障 Conch 0-外发孪生 3/3 自愈 + 绿色进化 Diff
3. [03_scenario_b_hitl.png](docs/screenshots/03_scenario_b_hitl.png) — 剧本 B：高额 `>= 50,000` Redis `GraphInterrupt` 挂起与 HITL 审批卡片
4. [04_scenario_c_saga.png](docs/screenshots/04_scenario_c_saga.png) — 剧本 C：`F12` 代理层金额篡改触发 UI-Only 对账拦截与双端自动 `VOIDED` 冲销
5. [05_chaosbench_tab.png](docs/screenshots/05_chaosbench_tab.png) — ChaosBench 12 类故障 240 单同底座消融与 `browser-use==1.0.9` SOTA 正面对照面板
6. [06_heterogeneous_portal.png](docs/screenshots/06_heterogeneous_portal.png) — 切换第二真实异构系统 `Legacy Expense Portal (:8104)` 端到端闭环实况
7. [07_ecosystem_telemetry.png](docs/screenshots/07_ecosystem_telemetry.png) — openJiuwen 6 大核心生态组件实时遥测看板（`GET /api/ecosystem/telemetry`）

---

## 四、openJiuwen 生态沉淀资产与社区贡献（提交包目录 `ecosystem/contributions/`；资产源码位于代码仓 `ecosystem_assets/`）

- **4 个零 Dolibarr 耦合独立复用资产（均含单元测试 + `examples/`，已全量通过 `pytest ecosystem_assets/ -v`，见开源代码仓）**：
  1. `ecosystem_assets/openjiuwen-connector-legacy-mcp/` — 通用遗留 Web 系统零代码转幂等 `FastMCP` 连接器
  2. `ecosystem_assets/openjiuwen-plugin-redis-checkpointer/` — `RedisKVStore(BaseKVStore)` 与 `@CheckpointerFactory.register("redis")` 插件
  3. `ecosystem_assets/openjiuwen-plugin-conch-shadow-twin/` — `ConchShadowTwinSandbox` 0-外发安全沙箱与 SoM 标注插件
  4. `ecosystem_assets/openjiuwen-swarmskill-self-healing-ops/` — 6 角色通用自愈 SwarmSkill（附预打包 `.skill.zip`）
- **3 份社区上游 Issue / 标准 PR 补丁包（`openjiuwen==0.1.21`，见 `ecosystem/contributions/` 与代码仓 `docs/upstream_prs/`）**：[01_bugfix_pr_mcp_stdio_stdout_pollution.md](docs/community_contributions/01_bugfix_pr_mcp_stdio_stdout_pollution.md)（`agent-core#3358`） · [02_feature_pr_redis_base_kv_store.md](docs/community_contributions/02_feature_pr_redis_base_kv_store.md)（`agent-core#3359`） · [03_feature_rfc_shadow_sandbox_rail.md](docs/community_contributions/03_feature_rfc_shadow_sandbox_rail.md)（`jiuwenswarm#14405`）；Agentic Hub 标准发布清单见 `docs/agentichub_publish_guide.md`。

---

## 五、一键本地启动与合规验收命令

```bash
cp .env.example .env
docker compose up -d                      # 自动执行 docker/mariadb-init/ 建库授权 + Redis7 + Dolibarr + Expense Portal
pip install -e ".[full]" && playwright install chromium
uvicorn apps.ops_console.backend.api:app --host 127.0.0.1 --port 8100 --env-file .env

# 自动化验收与官方 4.2 提交包生成
python scripts/cleanup_dirty_records.py   # 验证 dual_db_posted_balanced: true
pytest tests/ -q                          # 全仓核心回归测试
pytest ecosystem_assets/ -q               # 4 个开源生态资产测试
python scripts/pack_submission.py         # 生成并通过 Section 4.2 自动化合规扫描
```

详尽文档见 [docs/architecture.md](docs/architecture.md)、[docs/technical_solution.md](docs/technical_solution.md)、[docs/deployment.md](docs/deployment.md)、[docs/ecosystem_report.md](docs/ecosystem_report.md) 与 `docs/agentichub_publish_guide.md`。
