# 蜂桥 BeeBridge 4.0 · 决赛答辩 PPT 核心结构大纲（11 页）

> 对齐 **2026 openJiuwen 智能体创新大赛决赛（DEMO 开发阶段）** 四大评分维度：**创新与应用价值（30%）+ 技术与系统能力（30%）+ 生态深度使用（20%）+ 生态反哺贡献（20%）**。

---

## Slide 1 · 封面与核心主张
- **标题**：蜂桥 BeeBridge 4.0：面向无 API 老系统的零试错自愈 MCP 网关
- **参赛队伍**：`U一点难队` · 基于 `openjiuwen==0.1.21` & `JiuwenSwarm (agent_teams)`
- **一句话定位**：**常态 0-Token 热执行 · 异常 Conch 断网 0-试错自愈 · 跨库 0-脏账可信闭环**

## Slide 2 · 行业痛点与设计边界
1. 遗留 ERP/报销/政务系统无写接口且禁直连库；静态脚本遇 ID 漂移（F01）、同义文案替换（F02）、表格列序调换（F03）、嵌套 iframe（F04）、确认弹窗（F05/F06）、Canvas（F08）即瘫痪。
2. 纯在线 VLM Agent 在线试错成本高、脏账多：同底座 `Ablation-Online-VLM` 实测均值 **`21,042.0 tok/单`**、**`46` 次生产试错**、**`91` 次愈合期外发写**、**`7` 笔脏账（`11.7%`）**；官方 **`browser-use==1.0.9`**（零先验通用探索，F01–F12 30 单/组实测）闭环仅 **`26.7%`**、均值 **`76,932.3 ms/单`**（`P95 90,772.4 ms`）、且产生 **`1` 笔跨库孤儿脏账**。
3. 商业老系统（Dolibarr **GPL-3.0**）隔离边界要求：零 GPL 源码合入，严格容器化独立通信。

## Slide 3 · 全栈五层架构与六角色协同（`docs/screenshots/01_studio_standby.png`）
- 三大主入口（`api.py` / `mcp_server.py` / `run_bench.py`）唯一收口 `BeeBridgeSwarmOrchestrator`。
- 6 角色经 `InProcessMessager`（`<role>@<run_id>` 按次隔离）完成真实 P2P 派单；`ConcurrencyGovernor` 与 `BudgetLedger` 前置护航。
- 控制面实现零死角鉴权（HTTP `401` / WS `4401`）+ 双密钥 Maker-Checker 隔离 + SSRF 门控 + 四域解耦 Router + `X-Trace-Id` 结构化日志 + 滑动限流（`12 req/min`）。

## Slide 4 · 核心创新一：Conch 断网影子数字孪生（`docs/screenshots/02_scenario_a_healed.png`）
- `CredentialVault` 自动脱敏 + Playwright `route()` 硬阻断外发写操作（**`outbound_prod_calls == 0`**）。
- Weaver 借 SoM 红框与 `qwen3-vl-plus` 生成补丁后，必须通过 **3/3 边界单据形式化不变量检验** 才回编译为 `.skill.zip`。
- 复发同类改版重归 **`0.0 Token`**，控制台可点击 `外发写: 0` 检验明细并支持 **7 帧 Time-Travel** 回放。

## Slide 5 · 核心创新二：Redis `GraphInterrupt` + UI-Only 对账 Saga（`03_scenario_b_hitl.png`, `04_scenario_c_saga.png`）
- 高额 `>= 50,000` 或 `F10` 验证码安全挂起至 Redis 7 AOF（`RedisKVStore` 实现 `BaseKVStore`，跨进程重启恢复率 **`0% → 100%`**）。
- 生产态 `DB_ORACLE_MODE=false` 严守 UI-Only 只读核对；代理层真注入 `F12`（`:8102` 0.9× 金额篡改）或 `F11` HTTP 500 立即触发 UI Saga 逆序作废并留存 SHA-256 审计链。

## Slide 6 · 核心创新三：双异构真实老系统与 `beebridge profile-init` 自动接入（`06_heterogeneous_portal.png`）
- 除双 Docker `Dolibarr`（PHP+MariaDB）外，已端到端打通自研第二异构 SSR HTML + `<form>` + SQLite（`migrations/001_init.sql` + `schema_migrations`）靶机 `Legacy Expense Portal (:8104)`。
- 新增 `beebridge profile-init` Playwright DOM 自动探测生成器（自动输出 `TargetSystemProfile` 草稿）与前端 **Zero-Code Profile 导入弹窗**，零核心改码即时生成幂等 FastMCP 工具与自愈闭环。

## Slide 7 · 系统稳定性与并发压测硬核实证（`docs/soak_test_summary.md`）
- 循环 KEY `BrowserSemaphore("live"|"twin")` + `async with managed_playwright_browser()`；新增 Redis Lua 滑动窗口限流、`SET NX PX` 分布式幂等锁与 Redis Pub/Sub 事件总线（离线平滑降级至内存实现），暴露 `GET /metrics` Prometheus 5 类指标。
- **并发长稳压测**：满 30 分钟连续实跑 `1821.84s`，累计 **`1,082` 请求 / `0` 错误 / `0` 崩溃**（`156` A + `155` B挂起 + `155` B审批 + `154` C + `462` 只读探针 = `1,082`），全量只读（`n=462`）P50 `67.77 ms` / P95 `583.17 ms` · 核心写剧本（`n=620`）P50 `6,396.52 ms` / P95 `9,305.42 ms`，双池峰值 `2/1`（`<=2`），冷却后残余 **Chromium = `0`**，未调用 `demo/reset` 直查全表 `MariaDB doli_erp == doli_treasury`（`466/466` 条、`312/312` 入账）最终对称一致性 = **`True`**。

## Slide 8 · 真实外部 SOTA 正面对照（60 单）& 240 单同底座消融（`05_chaosbench_tab.png`）
- **vs `browser-use==1.0.9`（`max_steps=16, timeout=90s`, `qwen3-vl-plus`, 全 12 故障 F01–F12, 30 单/组 = 60 单）**：闭环率 **`100.0%` vs `26.7%`**（`+73.3 pp`，业务入账 **`70.0%` vs `0.0%`**，脏账 **`0` vs `1`**），均值 Token **`1,424.4` vs `29,972.7`**（`-95.2%`），速度 **`9.7×` 提升**（均值 `7,938.8 ms` / P95 `19,443.4 ms` vs 均值 `76,932.3 ms` / P95 `90,772.4 ms`）。*（公平边界：`BeeBridge` 处于预编译稳态运行期，可通过 `beebridge profile-init` 生成 Profile；`browser-use` 为零先验开放探索。）*
- **vs 同底座三组消融（240 单 × 12 故障）**：安全闭环 **`100.0%` vs `36.7%/66.7%/75.0%`**，愈合期生产外发写 **`0` vs `3~91` 次**，脏账 **`0` vs `7~10` 笔（`11.7%~16.7%`）**，复发 Token **`0.0` vs `21,103.8`**；BeeBridge 仅 3 单冷自愈耗 `13,810~14,602`（均 `14,252.3`）Token，其余 57/60 单均 **`0.0 Token`**，全局均值摊薄至 **`712.6 tok/单`**（`-96.6%`）。

## Slide 9 · 生态深度使用 & openJiuwen 生态遥测（`07_ecosystem_telemetry.png`）
- 全仓真实调用 `TeamSpec`, `SwarmflowInfra`, `InProcessMessager`, `ConcurrencyGovernor`, `BudgetLedger`, `BaseKVStore`, `CheckpointerFactory`, `PersistenceCheckpointer`, `GraphInterrupt`, `EvolutionStore`, `SkillUseRail`, `ExternalMemoryRail`, `FastMCP`。
- 内嵌控制台「openJiuwen 生态遥测」实时看板与自动化量化收益报告生成器（`generate_ecosystem_impact.py`）。

## Slide 10 · 生态反哺：4 个 Hub 资产 + 3 份上游 Issue 补丁提案（`ecosystem_assets/` & `docs/community_contributions/`）
- **4 个零业务耦合开源资产（7/7 pytest + 4 Examples 全绿，见开源代码仓）**：
  1. `openjiuwen-connector-legacy-mcp`（连接器）
  2. `openjiuwen-plugin-redis-checkpointer`（异步 `RedisKVStore(BaseKVStore)` + `@CheckpointerFactory.register("redis")`）
  3. `openjiuwen-plugin-conch-shadow-twin`（断网孪生零外发插件）
  4. `openjiuwen-swarmskill-self-healing-ops`（6 角色 SwarmSkill 含 `.skill.zip`）
- **3 份直击社区真实痛点上游 PR 补丁包（`docs/upstream_prs/`）与 Agentic Hub 上架清单（`docs/agentichub_publish_guide.md`）**：`agent-core#3358` MCP `stdio` `stdout` 污染修复（已定位 `default_impl.py:L350`）、`agent-core#3359` `RedisKVStore` 贡献与 `jiuwenswarm#14405` `ShadowSandboxRail` RFC。

## Slide 11 · 团队介绍与分工（`U一点难队` · 北京邮电大学）

| 成员角色 | 姓名 / 单位 | 核心分工与交付模块 |
| :--- | :--- | :--- |
| **队长 / 系统总架构师** | **王凯** · 北京邮电大学 | `BeeBridgeSwarmOrchestrator` 六角色协同拓扑、FastMCP 网关、多系统 `TargetSystemProfile` 协议设计 |
| **核心研发 / 安全与孪生** | **柴宇航** · 北京邮电大学 | `Conch` 断网影子孪生沙箱、SoM + 多模态自愈闭环、JIT 技能热编译与 `.skill.zip` 演进 |
| **金融风控 / 状态持久化** | **刘书凯** · 北京邮电大学 | `RedisKVStore(BaseKVStore)`、`GraphInterrupt` 跨重启断点、UI-Only 对账与 Saga 冲销 |
| **前端控制面 / 交互体验** | **陈方琳** · 北京邮电大学 | `BeeBridge Studio 4.0` 零翻页控制面、7 帧 Time-Travel、生态遥测与 GitHub Pages 静态交互演练台 |
| **混沌评测 / 开源生态共建** | **李晨鑫** · 北京邮电大学 | 12 类混沌代理注入器、`ChaosBench`（240 单消融 + `browser-use` SOTA）、30 分钟长稳压测与 4 个 Hub 生态资产 / 上游 Issue 提案 |
