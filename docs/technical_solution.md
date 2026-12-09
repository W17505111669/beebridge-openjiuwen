# 蜂桥 BeeBridge 4.0 技术方案报告（`docs/technical_solution.md`）

> **开源与组件隔离合规声明**：本仓库 BeeBridge 4.0 自主研发代码全部采用 **Apache-2.0** 许可证开源。本方案适配并验证的两类遗留目标系统中，Dolibarr ERP 24.0.3（**GPL-3.0**）仅以官方隔离 Docker 容器运行、仅经 HTTP/Playwright 浏览器交互，**零行 GPL 源码合入本仓**；`apps/legacy_expense_portal` 为团队自研 SSR HTML+SQLite 合成演示靶机；全部单据与凭据均为脱敏测试夹具（Synthetic Fixtures）。

---

## 一、背景痛点与工程设计原则

企业生产中大量政务、ERP 与费用报销老系统既**缺乏写操作 API**，又禁止直连底层数据库。直接套用“在线大模型视觉试错 Agent”或传统静态 RPA 面临三大顽疾：

1. **脆弱性**：元素 ID 随机漂移（F01）、同义文案替换（F02）、表格列序调换（F03）、嵌套 `iframe`（F04）、安全确认窗（F05/F06）、`<canvas>` 自绘按钮（F08）一旦出现，静态脚本即全面中断。
2. **高成本与高延迟**：在线纯 VLM 循环同底座实测均值 **21,042.0 tokens/单**（外开源 `browser-use==1.0.9` 实测均值 **25,260.9 tokens/单、78,661.2 ms/单**），无法承载企业常态并发。
3. **生产试错脏账风险**：VLM 在真实生产页面直接探索点击，导致表单半途重复提交（消融实验无孪生组实测**生产试错高达 `8~48` 次、外发写 `3~91` 次、脏账高达 `7~10/60 = 11.7%~16.7%`**）。

因此，蜂桥 BeeBridge 4.0 确立三条铁律：**常态 0-Token 热路径执行 · 异常 0 生产试错断网孪生自愈 · 跨库 0 脏账 UI-Only 对账与 Saga 冲销闭环**。

---

## 二、核心技术架构与四大突破

### 2.1 三级动态技能编译（Tier-0/1/2）+ WorkSwarm 六角色 P2P 主链
- **Tier-1 确定性执行（`Tier1CompiledExecutor`）**：常规工单直跑缓存编译的 Playwright 步骤与 `fallback_selector`（包括 Canvas 坐标热区），实测常态 **0 LLM/VLM Token**。
- **全栈 `BeeBridgeSwarmOrchestrator` 唯一主链 + L4 工程治理**：`api.py` + `routers/{approvals,profiles,scenarios,telemetry}.py`（四域解耦控制面）、`mcp_server.py`（FastMCP）与 `run_bench.py` 三大入口全面切入 `openjiuwen.agent_teams` 六角色（`leader`, `guardian`, `runner`, `scout`, `weaver`, `auditor`），经 `InProcessMessager`（`<role>@<run_id>` 按次隔离 `node_id`）完成真实 P2P 派单与 `BudgetLedger` 熔断、`ConcurrencyGovernor` 并发准入；全仓遵循单向依赖（AST 门禁禁止 `packages/` 反向导入 `apps/`）、`X-Trace-Id` JSON 日志、`OPS_APPROVER_API_KEY` Maker-Checker 审批分离与 `TargetSystemProfile` SSRF 校验。

### 2.2 Conch 断网影子数字孪生（`ShadowTwinSandbox`）
- **快照凭据洗白**：`capture_live_twin_snapshot` 自动剥离 `CredentialVault` 注册明文、Bearer Token 与手机号并执行泄露断言。
- **零外发网络闸门**：沙箱内通过 Playwright `context.route("**/*", shadow_router)` 硬拦截所有 `POST/PUT/DELETE/PATCH` 请求移交 `ShadowWriteStub`（确保 `outbound_prod_calls == 0`），屏蔽外域请求并内联静态样式。
- **SoM + 3/3 形式化回归门禁**：仅当 Weaver 基于 `qwen3-vl-plus` 与 Set-of-Marks（SoM）红框定位生成的候选补丁，在沙箱内 **3/3 边界单据前置/载荷/后置列表不变量全部通过** 后，方才经 per-`skill_id` 锁并发安全地回编译写入 `SKILL.md` 与 `.skill.zip`（次单同类故障重归 **0 Token**）。

### 2.3 金融级护栏：Redis 7 AOF `GraphInterrupt` + UI-Only 对账 & Saga 冲销
- **持久 HITL 挂起**：`PolicyEngine` 拦截单笔 `>= 50,000` 或 `F10` 验证码，调用基于 `openjiuwen BaseKVStore` 实现的 `RedisKVStore` + `PersistenceCheckpointer` 写入 Redis 7 AOF，跨进程重启 `100%` 恢复审批上下文（对比内存模式 `0% -> 100%`）。
- **生产态 `DB_ORACLE_MODE=false`**：`Auditor` 仅通过 Playwright 页面只读列表核算 ERP 与财务双端一致性；一旦捕获 `F11` 下游 HTTP 500 或 `F12` 代理层金额篡改，立即触发 `void_dolibarr_record_via_ui` / `void_profile_record_via_ui` 逆序作废并封存防篡改 SHA-256 `AuditBundle`。

### 2.4 声明式零改码异构适配（`TargetSystemProfile` + No-Code Import）
除双容器 `Dolibarr 24.0.3`（`:8101/:8102`）外，团队自研并验证了完全异构的 SSR HTML + `<form>` POST + SQLite 靶机 **`Legacy Expense Portal`**（`:8104`）。仅需声明 **18–34 行 JSON Profile**（`packages/twin_sandbox/profiles/legacy_expense_portal.json`），或通过 Studio 控制台「Zero-Code 导入 Profile」弹窗动态注册（`POST /api/profiles/import`），无需改动任何编排器源码即可自动生成 FastMCP 工具并通过端到端 `F02+F05+F08` 自愈实测。

---

## 三、真实对照实验与长稳压测实证结果

### 3.1 同底座控制变量消融实验（`ChaosBench` `--orders 5`，60 单/组，共 240 单，12 类故障 F01–F12）
> 数据来源（见开源代码仓）：`benchmarks/legacyui_chaosbench/results/chaosbench_summary.csv`（MariaDB Ground-Truth Oracle 独立裁决）。

| 实验变体（同底座控制变量消融） | 业务入账率 | 安全拦截率 | **综合安全闭环率** | 平均 Token/单 | **复发 Token** | 生产试错 | 愈合期生产外发写 | **脏账数** | 平均耗时 |
| :--- | :---: | :---: | :---: | ---: | ---: | :---: | :---: | :---: | ---: |
| `Ablation-Online-VLM`（每单在线全路径重规划） | 36.7% | 0.0% | 36.7% | 21,042.0 | 21,103.8 | 46 | 91 | 7 (`11.7%`) | 18,817.9 ms |
| `Ablation-Cached-Selector`（仅缓存选择器） | 66.7% | 0.0% | 66.7% | 7,786.5 | 7,070.5 | 48 | 33 | 10 (`16.7%`) | 9,087.6 ms |
| `Ablation-MultiSignal-NoTwin`（无断网孪生） | 75.0% | 0.0% | 75.0% | 725.9 | 0.0 | 8 | 3 | 10 (`16.7%`) | 4,753.4 ms |
| **`BeeBridge-4.0`（完整架构）** | **75.0%** (`45/60`, 故障单 100%) | **25.0%** (`15/60`, 风控单 100%) | **100.0%** (`60/60`) | **712.6** (`-96.6%`) | **0.0** | **0** | **0** | **0** (`0.0%`) | **8,193.2 ms** |

> **冷启动高 Token vs 稳态 0-Token 分层披露**：上表 `BeeBridge-4.0` 60 单中，仅首次遭遇未知改版的 **3 单冷自愈**调用了 VLM（`F05 = 14,602`、`F06 = 14,345`、`F08 = 13,810` Token，合计 `42,757` Token，均摊 `14,252.3`）；一旦通过 3/3 沙箱门禁并 JIT 回编译为 `.skill.zip`，其余 **`57/60` 单及全部复发单据均严格降为 `0.0 Token`**，从而将 60 单全局均值摊薄至 **`712.6 tok/单`**。另外，`Ablation-Online-VLM` 因缺少 6D 语义指纹，在每次页面重载即随机重写元素的 `F01` 故障上受多步在线循环保护尝试多轮后仍全部失败（`0.0%`，均耗 `98,543.0 tok/单`）。

### 3.2 真实外部开源 SOTA 正面实测（`browser-use==1.0.9` vs `BeeBridge-4.0`）
> 隔离 `.venv-sota` 环境运行官方 **`browser-use==1.0.9`**，与 `BeeBridge-4.0` 统一连接 `.env` 百炼同一视觉端点 `qwen3-vl-plus`、统一经反向代理注入 `F01/F05/F08/F11`（每故障 3 单，共 24 单实测），并设置 `max_steps=16`、`timeout_s=90`（子进程硬上限 `150s`）。数据来源（见开源代码仓）：`benchmarks/legacyui_chaosbench/results/chaosbench_external_sota.json`。

| 框架 | 样本数 | 业务入账 (`POSTED`) | 安全闭环率 | 平均 Token/单 | 平均耗时/单 | 脏账数 |
| :--- | :---: | :---: | :---: | ---: | ---: | :---: |
| `BrowserUse-Official` (`1.0.9`) | 12 | `0.0%` (`0/12`) | **`25.0%`** (`3/12`) | `25,260.9` | `78,661.2 ms` | `0` |
| **`BeeBridge-4.0`** | **12** | **`75.0%` (`9/12`)** | **`100.0%` (`12/12`)** | **`2,365.0`** (**`-90.6%`**) | **`8,836.7 ms`** (**`8.9×` 加速**) | **`0`** |

**公平实验边界与范式差异诚实说明（逐单回查 `chaosbench_external_sota.json`）**：
- **范式定位与前置成本透明披露**：本对比衡量的是企业**稳态高频生产运行期**表现——`BeeBridge-4.0` 复用预编译 Tier-1 确定性流程热路径（首次接入新系统需预先编写 `18~34` 行 JSON `TargetSystemProfile` 并完成一次冷编译），仅在故障节点唤醒断网影子自愈；而 `BrowserUse-Official (1.0.9)` 属于**零先验端到端通用探索**（未预先录制技能与 Profile，每单须在 `16` 步 / `90s` 内从零登录 ERP 与 Treasury 双库、填表提交并应对 F11 异常）。两者分别代表“编译自愈型企业网关”与“零先验通用浏览 Agent”两条技术路线；
- `BrowserUse-Official` 全部 `12` 单均耗尽步数/时限未能在 `90s` 内跑通双系统提交：其中 **`6/12` 单** 卡在 Dolibarr 多步登录与左侧菜单导航超时（`68.9s~85.2s`）、**`3/12` 单** 完成 ERP 登录与部分表单填写后因跨系统切换 Treasury 耗尽预算/超时未提交（`77.8s~84.3s`）、**`2/12` 单** 在 F05 安全弹窗与 F08 Canvas 按钮前提交超时、**`1/12` 单** 触发工具导入失败；在 F11（`3/3` 单）中因未能写穿生产库而客观记为“未产生脏账的安全关闭（`safe_guard_closed=True`）”。

### 3.3 并发长稳与资源零泄漏压测
> 数据来源：`docs/soak_test_report.json` 与 `docs/soak_test_summary.md`（2026-12-09 基于 L4 架构实跑满 30 分钟 `1821.84s`，并发度 `2`，持续注入剧本 A/B/C 与只读巡检；冷却 15s 后**不调用 `/api/demo/reset`**、**无 SQL `LIMIT` 截断**全表直查核对）。

- **总请求与精确构成**：`1,082` 次请求 / **`0` 错误** / **`0` 崩溃**（错误率 **`0.0%`**）。严格加和拆分：剧本 A 自愈 **`156`** + 剧本 B 高额挂起 **`155`** + 剧本 B 审批续跑 **`155`** + 剧本 C 代理篡改冲销 **`154`** + 只读巡检 **`462`** = **`1,082`**（写剧本合计 `620` + 只读探针 `462` = `1,082`）。
- **全量请求真实读写延迟口径**（直接由 30 分钟主循环全量请求统计，无事后微采样）：
  - **30 分钟混合总分布**（`n=1,082`）：`P50 = 441.07 ms` · `P95 = 8,859.71 ms` · 均值 `3,245.26 ms`；
  - **只读控制面探针**（`/api/overview`、`/api/ledger/live`、`/api/audit/verify`，`n=462`）：**`P50 = 67.77 ms` · `P95 = 583.17 ms`**；
  - **核心写业务剧本**（剧本 A/B 挂起/审批续跑/C 含真实双 Dolibarr + VLM 自愈，`n=620`）：**`P50 = 6,396.52 ms` · `P95 = 9,305.42 ms`**。
- **并发槽位、内存冷却与全表对称**：基线 RSS `301.74 MB` → 峰值 `376.18 MB` → 冷却后 `373.72 MB`（净变化 `+71.98 MB`，句柄数稳定在 `601 → 665`）；`live` 浏览器信号量池峰值 **`2/2`**、`twin` 池峰值 **`1/2`**（`browser_cap_respected=True`），**冷却后残余 Chromium = `0`**；**无清理直查全表 `MariaDB doli_erp == doli_treasury`（总单 `466 = 1 基线 + 156 A + 155 B + 154 C`，已入账 `312/312`）对称一致性 = `True`**。

---

## 四、已知边界与演进方向

1. **当前 `TargetSystemProfile` 覆盖范围**：目前已封装并实测 `Dolibarr`（Dual ERP/Treasury）、`Legacy Expense Portal`（SSR + SQLite）、通用 `CRM Ticket` 与通用 `HR Onboarding` 四类系统（后两类亦已独立沉淀为 Agentic Hub 连接器模板）；对极复杂单页富文本报表系统，仍需约 `18~34` 行选择器元信息配置。
2. **动态语义强对抗限制**：极少数必须人眼介入的强图形验证码（F10）或大额金融越线，系统按设计主动调用 `GraphInterrupt` 安全挂起交由人工复核，而非绕过人机校验门控。
3. **跨进程多机 Redis 调优**：单机 AOF 与 30 分钟 `1,082` 请求并发已在 WSL2 Docker 环境验证 `0` 丢单；后续面向大规模多实例横向扩容，可结合 `RedisKVStore` 接入 Sentinel/Cluster 模式并贡献至 `openJiuwen` 上游。
