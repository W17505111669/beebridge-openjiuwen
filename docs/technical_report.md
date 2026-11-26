# 蜂桥 BeeBridge 4.0 技术报告与 openJiuwen 生态深度应用说明（Step 23）

## 1. 问题形式化定义
在金融、政企与制造场景中，大量核心遗留系统（ERP、财务、报关、社保）缺乏 API 与 MCP 接口。传统 RPA 依赖脆弱单点选择器，改版即停机；纯大模型 Browser Agent 每单消耗数万 Token 且存在生产环境盲目试错风险。蜂桥 4.0 提出 **Legacy-to-MCP + Record-to-Twin + JIT 冷热自编译** 架构，确保常态 0 Token 执行、改版离线零试错自愈与跨系统 100% 业务对账。

## 2. 六大核心技术实现
1. **零明文凭据沙箱（`credential_vault.py` & `sanitizer.py`）**：PBKDF2HMAC + Fernet 加密存储，大模型与日志仅可见 `{{VAULT:...}}` 占位符，外发快照强制通过 `verify_no_secret_leak` 断言。
2. **六维多信号指纹与歧义熔断（`fingerprint.py`）**：综合稳定属性、语义文案、可访问性角色、DOM 路径、邻近锚点与业务意图六维加权打分；当 `Top1 - Top2 < 0.12` 时强制抛出 `AmbiguityHaltError` 拒绝盲点。
3. **Record-to-Twin 隔离影子数字孪生（`packages/twin_sandbox/`）**：熔断瞬间捕获脱敏 DOM + HAR 快照，在断网隔离沙箱内由影子状态机桩拦截写请求，执行 L1/L2 自愈与 3 组边界单据形式化不变量回归。
4. **JIT 0 Token 技能回编译（`jit_compiler.py`）**：将孪生验证通过的修复轨迹静态编译回 Tier 1 技能并写回 `SKILL.md`，次单立即恢复 0 Token。
5. **持久化断点审批与跨系统 Saga 冲销（`saga_checkpointer.py` & `reconciler.py`）**：支持进程重启恢复，人工驳回或下游 500 时逆序调用预编译冲销技能，消除跨老系统脏账。
6. **SHA-256 链式审计账本与异常经验隔离（`audit_ledger.py`）**：连续失败经验自动转入 `QUARANTINED`，审计包串联前序哈希支持一键防篡改验真。

## 3. 专章：openJiuwen 生态组件深度应用与开源反哺
- **openJiuwen Core**：在 `saga_checkpointer.py` 中实现 `GraphInterrupt` + `InteractiveInput` 持久化断点恢复；在 `tier1_compiled.py` / `tier2_multimodal.py` 中实现确定性热路径与多模态自愈动态切换。
- **WorkSwarm（JiuwenSwarm）**：在 `packages/swarm_agents/agent_templates.yaml` 与 `swarmflow_entry.py` 中落地六角色 `SwarmFlow` 编排、渐进式工具暴露与 `--budget` 预算控制；在 `jit_compiler.py` 中对接 `/evolve` 与 `/teamskills pack`。
- **AgentOS Conch / Sandbox**：在 `twin_sandbox` 与 `credential_vault` 中落地零明文凭据隔离与生产写流量阻断。
- **开源反哺**：独立封装 `packages/openjiuwen_legacy_mcp/`（`LegacyMCPSelfHealingRail`）与 `benchmarks/legacyui_chaosbench/` 12 类改版评测基准。

## 4. LegacyUI-ChaosBench 实测结果
运行 `python3 benchmarks/legacyui_chaosbench/run_bench.py` 自动生成最新实测数据（详见 `benchmarks/legacyui_chaosbench/benchmark_results.csv` 与 `benchmark_summary.json`）。
