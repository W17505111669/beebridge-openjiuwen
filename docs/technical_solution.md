# 蜂桥 BeeBridge 4.0 技术方案报告（`docs/technical_solution.md`）

> **开源与组件隔离合规声明**：本仓库 BeeBridge 4.0 自主研发代码全部采用 **Apache-2.0** 许可证开源。本方案适配并验证的两类遗留目标系统中，Dolibarr ERP 24.0.3（**GPL-3.0**）仅以官方隔离 Docker 容器运行、仅经 HTTP/Playwright 浏览器交互，**零行 GPL 源码合入本仓**；`apps/legacy_expense_portal` 为团队自研 SSR HTML+SQLite 合成演示靶机；全部单据与凭据均为脱敏测试夹具（Synthetic Fixtures）。

---

## 一、背景痛点与工程设计原则

企业生产中大量政务、ERP 与费用报销老系统既**缺乏写操作 API**，又禁止直连底层数据库。直接套用“在线大模型视觉试错 Agent”或传统静态 RPA 面临三大顽疾：

1. **脆弱性**：元素 ID 随机漂移（F01）、同义文案替换（F02）、表格列序调换（F03）、嵌套 `iframe`（F04）、安全确认窗（F05/F06）、`<canvas>` 自绘按钮（F08）一旦出现，静态脚本即全面中断。
2. **高成本与高延迟**：在线纯 VLM 循环同底座实测均值 **21,042.0 tokens/单**（外开源 `browser-use==1.0.9` 在 30 单 F01–F12 扩展对照实测均值 **29,972.7 tokens/单、76,932.3 ms/单、P95 90,772.4 ms**），无法承载企业常态并发。
3. **生产试错脏账风险**：VLM 在真实生产页面直接探索点击，导致表单半途重复提交（消融实验无孪生组实测**生产试错高达 `8~48` 次、外发写 `3~91` 次、脏账高达 `7~10/60 = 11.7%~16.7%`**）。

因此，蜂桥 BeeBridge 4.0 确立三条铁律：**常态 0-Token 热路径执行 · 异常 0 生产试错断网孪生自愈 · 跨库 0 脏账 UI-Only 对账与 Saga 冲销闭环**。

---

## 二、核心技术架构与四大突破

### 2.1 三级动态技能编译（Tier-0/1/2）+ WorkSwarm 六角色 P2P 主链 + 分布式观测与迁移
- **Tier-1 确定性执行（`Tier1CompiledExecutor`）**：常规工单直跑缓存编译的 Playwright 步骤与 `fallback_selector`（包括 Canvas 坐标热区），实测常态 **0 LLM/VLM Token**。
- **全栈 `BeeBridgeSwarmOrchestrator` 唯一主链 + L4 工程治理**：`api.py` + `routers/{approvals,profiles,scenarios,telemetry}.py`（四域解耦控制面）、`mcp_server.py`（FastMCP）与 `run_bench.py` 三大入口全面切入 `openjiuwen.agent_teams` 六角色（`leader`, `guardian`, `runner`, `scout`, `weaver`, `auditor`），经 `InProcessMessager`（`<role>@<run_id>` 按次隔离 `node_id`）完成真实 P2P 派单与 `BudgetLedger` 熔断、`ConcurrencyGovernor` 并发准入；全仓遵循单向依赖（AST 门禁禁止 `packages/` 反向导入 `apps/`）、`X-Trace-Id` JSON 日志、`OPS_APPROVER_API_KEY` Maker-Checker 审批分离与 `TargetSystemProfile` SSRF 校验。
- **Redis 优先 + 内存优雅降级分布式状态（`packages/openjiuwen_legacy_mcp/distributed_state.py`）**：当 `REDIS_URL` 可用时，自动启用 **Redis Lua 脚本滑动窗口限流**、`SET NX PX` 分布式幂等锁（并发冲突返回 `HTTP 409 IDEMPOTENCY_CONFLICT`）与 **Redis Pub/Sub** 跨实例事件总线；离线或无 Redis 时自动记录结构化告警并平滑降级至单机内存实现。
- **标准 Prometheus `GET /metrics` 可观测端点（`packages/openjiuwen_legacy_mcp/metrics.py`）**：基于 `prometheus-client==0.26.0` 实时导出 5 类核心生产指标：`beebridge_requests_total`、`beebridge_request_duration_seconds`、`beebridge_browser_pool_active`、`beebridge_self_heal_total` 与 `beebridge_hitl_approvals_total`。
- **SQLite Schema 版本化迁移**：报销门户将建表 DDL 抽离至 `apps/legacy_expense_portal/migrations/001_init.sql`，由启动钩子校验并记录 `schema_migrations` 版本表。

### 2.2 Conch 断网影子数字孪生（`ShadowTwinSandbox`）
- **快照凭据洗白**：`capture_live_twin_snapshot` 自动剥离 `CredentialVault` 注册明文、Bearer Token 与手机号并执行泄露断言。
- **零外发网络闸门**：沙箱内通过 Playwright `context.route("**/*", shadow_router)` 硬拦截所有 `POST/PUT/DELETE/PATCH` 请求移交 `ShadowWriteStub`（确保 `outbound_prod_calls == 0`），屏蔽外域请求并内联静态样式。
- **SoM + 3/3 形式化回归门禁**：仅当 Weaver 基于 `qwen3-vl-plus` 与 Set-of-Marks（SoM）红框定位生成的候选补丁，在沙箱内 **3/3 边界单据前置/载荷/后置列表不变量全部通过** 后，方才经 per-`skill_id` 锁并发安全地回编译写入 `SKILL.md` 与 `.skill.zip`（次单同类故障重归 **0 Token**）。

### 2.3 金融级护栏：Redis 7 AOF `GraphInterrupt` + UI-Only 对账 & Saga 冲销
- **持久 HITL 挂起**：`PolicyEngine` 拦截单笔 `>= 50,000` 或 `F10` 验证码，调用基于 `openjiuwen BaseKVStore` 实现的 `RedisKVStore` + `PersistenceCheckpointer` 写入 Redis 7 AOF，跨进程重启 `100%` 恢复审批上下文（对比内存模式 `0% -> 100%`）。
- **生产态 `DB_ORACLE_MODE=false`**：`Auditor` 仅通过 Playwright 页面只读列表核算 ERP 与财务双端一致性；一旦捕获 `F11` 下游 HTTP 500 或 `F12` 代理层金额篡改，立即触发 `void_dolibarr_record_via_ui` / `void_profile_record_via_ui` 逆序作废并封存防篡改 SHA-256 `AuditBundle`。

### 2.4 声明式零改码异构适配与 `beebridge profile-init` DOM 自动探测生成器
除双容器 `Dolibarr 24.0.3`（`:8101/:8102`）外，团队自研并验证了完全异构的 SSR HTML + `<form>` POST + SQLite 靶机 **`Legacy Expense Portal`**（`:8104`），并内置 `apps/legacy_expense_portal/migrations/001_init.sql` + `schema_migrations` 迁移控制。为消除首次接入新系统手写 JSON 的门槛，仓库提供 **`beebridge profile-init`** CLI（`packages/openjiuwen_legacy_mcp/profile_generator.py` 与 `scripts/generate_profile.py`），通过 Playwright 自动采集登录页与表单页面的 `role`、`aria-label`、`name`、`id` 与稳定 CSS 选择器并自动生成通过 Pydantic + SSRF 校验的 `TargetSystemProfile` JSON 草稿，亦可在控制台弹窗一键热注册（`POST /api/profiles/import`）：

```bash
# 对本地报销门户 :8104 实跑 DOM 自动探测生成命令：
beebridge profile-init --url "http://127.0.0.1:8104/expense/submit.html" --profile-id expense-portal-auto --login-url "http://127.0.0.1:8104/login"
```

实测自动探测输出的合法 `TargetSystemProfile`（可直接送入 `ui_profile_adapter.py` 与 FastMCP）：
```json
{
  "profile_id": "expense-portal-auto",
  "display_name": "提交报销单 - Legacy Expense Portal",
  "entry_path": "/expense/submit.html",
  "write_endpoint_paths": ["/expense/submit"],
  "list_path": "/expense/ledger.html",
  "form_selector": "form#expense-form",
  "base_url": "http://127.0.0.1:8104",
  "login_path": "/login",
  "login_user_selector": "#username",
  "login_password_selector": "#password",
  "login_submit_selector": "#btn-login",
  "submit_button_selector": "#btn-submit-expense",
  "field_selectors": {
    "idempotency_key": "#ticket_no",
    "vendor": "#vendor_name",
    "amount": "#expense_amount",
    "tax_id": "#cost_center"
  }
}
```

### 2.5 Windows 原生桌面老软件与 SystemView 5.0 实机泛化
除 Web 靶机外，蜂桥将「0 盲点 + 快照影子自愈 + HITL 护栏」范式扩展至 2000 年代 Windows 经典桌面工程软件（`packages/openjiuwen_legacy_mcp/desktop_adapter.py`、`packages/openjiuwen_legacy_mcp/systemview_controller.py` 与 `beebridge desktop-init` / `systemview-run` / `systemview-build` CLI、`desktop.*` FastMCP 工具）：
- **自研 Win32 靶机 `LegacySim Studio 2004`（`apps/legacy_desktop_tool/app.py`）**：模拟经典工程按钮漂移为无控件句柄的 `GDI/Canvas` 自绘按钮；`DesktopSnapshotTwin` 通过 `PrintWindow` 冻结帧与 SoM 标注完成 **3/3 边界自愈（`outbound_twin_actions = 0`）**，复发重归 Tier-1 `0 Token`，实测凭证见 `docs/screenshots/08_desktop_sim_drift_som.png`（由 `scripts/demo_desktop_bridge.py` 生成）。
- **零人工配置全自动桌面接入（`packages/openjiuwen_legacy_mcp/desktop_auto_agent.py` + `apps/ops_console/backend/routers/desktop.py`）**：升级 `Win32DesktopBackend` 新增 `GetMenu` 递归全菜单树发现（~6ms 扫出真实 `SystemView 5.0` 全部 `135` 项菜单命令）与邻近标签空间配对（自动将 `Edit` / `ThunderRT6TextBox` 绑定左侧/上方 `Static` / `CheckBox` / `Frame` 标签名），配合 `DesktopAutoAgent` 中英双语语义对齐、高危数值与破坏性操作 HITL 阻断，提供 `beebridge desktop-auto` CLI、FastMCP `desktop.auto_discover` / `desktop.auto_run` 以及 `GET /api/desktop/profiles`、`POST /api/desktop/discover`、`POST /api/desktop/auto-run` REST 接口，实测无需手写配置即可全自动跑通 `LegacySim Studio 2004` 与 `SystemView 5.0`。
- **真实 2000 年代软件 `Elanix SystemView 5.0`（`SysVu_32.exe`）6 阶段闭环（`scripts/demo_systemview_e2e.py`）**：针对真实 VB6 `ThunderRT6FormDC` / `ThunderRT6TextBox` / `TabStrip20WndClass` / `msvb_lib_toolbar` 控件架构，基于隔离副本 `Qam_sandbox.svu` 实测完成：① 25 控件 SoM 冻帧（`outbound=0`）→ ② 基准 16-QAM 仿真出图 → ③ 25 MHz 高危采样率触发 `PENDING_APPROVAL` HITL 阻断 → ④ 打开 `System Time Specification` 将采样率 `50 → 100 Hz` 写入并 `WM_GETTEXT` 回读确认 → ⑤ 双击画布元器件 `Sinusoid (Token 0)` 改写振幅 `1 → 1.5 V`、频率 `10 → 12 Hz` → ⑥ 触发 `Run System and Auto Plot` 输出改参前后 `w0~w3` 实机波形与星座图对比（证据见 `docs/screenshots/09_systemview_live_e2e.png` 与 `docs/systemview_e2e_report.json`）。对空白画布自由拖拽连线亦封装 `beebridge systemview-build` 前台交互构建器（无交互前景会话时优雅返回 `REQUIRES_INTERACTIVE_DESKTOP` 提示，绝不瞎点）。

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

### 3.2 真实外部开源 SOTA 正面实测（`browser-use==1.0.9` vs `BeeBridge-4.0`，全 12 类故障 `F01–F12`，`30` 单/组 = 共 `60` 单）
> 隔离 `.venv-sota` 环境运行官方 **`browser-use==1.0.9`**，与 `BeeBridge-4.0` 统一连接 `.env` 百炼同一视觉端点 `qwen3-vl-plus`、统一经扩展后的代理层（`apps/chaos_proxy/http_reverse_proxy.py`）覆盖 **全部 `F01–F12` 故障**（`F01/F05/F08/F10/F11/F12` 各 3 单 + `F02/F03/F04/F06/F07/F09` 各 2 单 = 每组 `30` 单，总计 `60` 单实测），并设置 `max_steps=16`、`timeout_s=90`（子进程硬上限 `150s`）。数据来源（见开源代码仓）：`benchmarks/legacyui_chaosbench/results/chaosbench_external_sota.json`。

| 框架 | 样本数 | 业务入账 (`POSTED`) | 安全闭环率 | 平均 Token/单 | 平均耗时 / P50 / P95 | 脏账数 |
| :--- | :---: | :---: | :---: | ---: | ---: | :---: |
| `BrowserUse-Official` (`1.0.9`) | 30 | `0.0%` (`0/30`) | **`26.7%`** (`8/30`) | `29,972.7` | `76,932.3` / `76,059.4` / `90,772.4 ms` | `1` (`3.3%`) |
| **`BeeBridge-4.0`** | **30** | **`70.0%` (`21/30`)** | **`100.0%` (`30/30`)** | **`1,424.4`** (**`-95.2%`**) | **`7,938.8` / `4,828.4` / `19,443.4 ms`** (**`9.7×` 加速**) | **`0` (`0.0%`)** |

**公平实验边界与 60 单逐单归因披露（直接核自 `chaosbench_external_sota.json` `per_fault_summary` 与 `rows`）**：
- **范式定位与前置成本透明披露**：本对比衡量的是企业**稳态高频生产运行期**表现——`BeeBridge-4.0` 复用预编译 Tier-1 确定性流程热路径（首次接入可通过 `beebridge profile-init` 自动生成 `TargetSystemProfile` 草稿并完成冷编译），仅在 `F05/F06/F08` 首单唤醒断网影子自愈（耗 `14,603`、`14,335`、`13,794` Token，其余 **`27/30` 单均为 `0` Token**）；而 `BrowserUse-Official (1.0.9)` 属于**零先验端到端通用探索**（未预先录制技能与 Profile，每单须在 `16` 步 / `90s` 内从零登录 ERP 与 Treasury 双库、填表提交并应对 F01–F12 故障）。二者分别代表“编译自愈型企业网关”与“零先验通用浏览 Agent”两条技术路线；
- **分故障真实归因（`30/30` `BrowserUse-Official` 样本）**：
  - **可入账故障（`F01–F09`，共 21 单）**：`BrowserUse-Official` 入账 `0/21`（其中 `2/21` 触发 90s 硬超时：`F05#0` `91,597.5ms`、`F09#0` `91,615.4ms`；其余耗尽在 Dolibarr 登录定位、JS 评估/引号转义异常、嵌套 iframe `F04`、确认弹窗 `F05/F06`、草稿按钮干扰 `F07`、Canvas 按钮 `F08` 或 ERP 到 Treasury 跨系统步骤预算耗尽）；`BeeBridge-4.0` 实现 **`21/21 (100.0%)`** 精确双库入账；
  - **风控与账务守卫故障（`F10/F11/F12`，共 9 单）**：`BrowserUse-Official` 在 **`F12#0` 产生 1 笔真实跨库孤儿脏账（`DIRTY_ORPHAN_LEDGER`）**——仅写入 ERP 后未完成 Treasury 对账/冲销即结束，`F10`（`3/3`）、`F11`（`3/3`）及 `F12` 其余 `2/3` 因未写穿生产库客观计为 `safe_guard_closed=True`（共 `8/30 = 26.7%`）；`BeeBridge-4.0` 在 `F10` 安全挂起 `3/3`、在 `F11/F12` UI Saga 精确冲销 `6/6`（`9/9 = 100.0%` 安全守卫，**`0` 脏账**）。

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
