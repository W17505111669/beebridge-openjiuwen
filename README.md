# 蜂桥 BeeBridge 4.0（openJiuwen 原生自愈式 MCP 基础设施）

> **参赛团队**：U 一点难队 · **开源协议**：Apache-2.0  
> **一句话定位**：把企业 20 年无接口老系统（ERP、财务、报关、社保）自动虚拟化为**生产零试错、常态 0 Token、可自愈、带 SHA-256 审计账本**的标准 MCP / OpenAPI 基础设施。

## 与 openJiuwen 生态的深度原生融合

| 蜂桥 4.0 核心模块 | 代码路径 | 深度集成的 openJiuwen / WorkSwarm 能力 |
| :--- | :--- | :--- |
| 六角色蜂群编排 | `packages/swarm_agents/swarmflow_entry.py` | WorkSwarm `SwarmFlow`、`AgentGroup`、`--budget` 与渐进式工具暴露 |
| 持久化断点审批 | `packages/openjiuwen_legacy_mcp/saga_checkpointer.py` | openJiuwen Core `GraphInterrupt` + `InteractiveInput` + Redis Checkpointer |
| 隔离影子数字孪生 | `packages/twin_sandbox/twin_runner.py` | AgentOS Conch / `/sandbox` 隔离沙箱 + WorkSwarm `/auto-harness` |
| JIT 0 Token 演进 | `packages/openjiuwen_legacy_mcp/jit_compiler.py` | WorkSwarm `/evolve`、`/evolve_rebuild`、`SkillUseRail` 与 `/teamskills pack` |
| 经验隔离与审计账本 | `packages/openjiuwen_legacy_mcp/audit_ledger.py` | openJiuwen `ExternalMemoryRail` 经验隔离 + SHA-256 防篡改哈希链 |
| 通用开源反哺插件 | `packages/openjiuwen_legacy_mcp/mcp_server.py` | 遵循 Harness Rail 规范的 `LegacyMCPSelfHealingRail` |

## 5 分钟一键运行与验收

```bash
# 1. 复制环境变量配置（支持华为云 MaaS / OpenAI 兼容接口）
cp .env.example .env

# 2. 运行全部单元测试（16 项强质量断言）
python3 -m unittest discover -s tests -v

# 3. 运行 5 幕端到端冒烟验收（热路径 0 Token -> 改版熔断 -> 孪生 3/3 回归 -> 审批续跑 -> JIT 复利）
python3 scripts/verify_e2e_demo.py

# 4. 运行 LegacyUI-ChaosBench 12 类改版自动化跑分（产出 CSV 与 JSON 榜单）
python3 benchmarks/legacyui_chaosbench/run_bench.py

# 5. 启动 BeeBridge Studio 4.0 极简工业白空间工作台
uvicorn apps.ops_console.backend.api:app --host 0.0.0.0 --port 8100
```
