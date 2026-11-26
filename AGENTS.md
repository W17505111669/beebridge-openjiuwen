# 蜂桥 BeeBridge 4.0 · 全局工程开发规范（AGENTS.md）

## 1. 核心定位
**蜂桥 BeeBridge 4.0** 是参加 2026 首届 **openJiuwen 智能体创新大赛** 的旗舰级开源作品，定位为基于 [openJiuwen Core](https://github.com/openJiuwen-ai/agent-core/blob/develop/README.zh.md) 与 [WorkSwarm（JiuwenSwarm）](https://github.com/openJiuwen-ai/jiuwenswarm/blob/develop/README_CN.md) 构建的**「面向无接口老系统的自愈式 MCP/API 虚拟化网关与生产零试错数字员工底座」**。

## 2. 技术栈锁定
- **后端与 Agent 内核**：Python 3.11+、FastAPI、Pydantic、Playwright（异步）、openJiuwen Core、WorkSwarm（`pip install workswarm`）、Redis（持久化 Checkpointer）。
- **推理模型端点**：全部通过 `.env` 环境变量注入，默认兼容 **华为云 MaaS** 与 OpenAI-Compatible API，支持文本 LLM 与视觉 VLM 端点分离配置。
- **控制面前端**：极简瑞士工业白双屏空间工作台（`apps/ops_console/frontend/`），包含生产老系统实景、Conch 影子数字孪生、WorkSwarm 六角蜂群拓扑与 7 帧时间轴回放。

## 3. 五条不可违反的代码红线
1. **生产零在线试错**：严禁在生产执行面让大模型直接猜点试错；所有改版自愈必须先经 `Record-to-Twin` 影子数字孪生离线完成 L1/L2 修复并通过 3/3 形式化不变量回归。
2. **零明文凭据边界**：严禁任何明文密码、Cookie、API Key 或敏感 PII 进入 LLM Prompt、追踪日志或快照文件；凭据只能经 `CredentialVault` 在底层动作执行瞬间安全代填。
3. **禁止静态假数据**：控制台指标、审计存证与 `LegacyUI-ChaosBench` 12 类跑分榜单必须由真实执行事件流与真实测试日志生成。
4. **深度原生融合 openJiuwen / WorkSwarm**：核心编排、断点审批、经验记忆与技能演进必须对齐 `SwarmFlow`、`GraphInterrupt`、`ExternalMemoryRail`、`SkillUseRail`、`/evolve` 与 `/auto-harness`。
5. **强测试与零未处理异常**：每个核心模块必须提供对应单元测试（兼容 `pytest` 与 `unittest`），全量类型注解，统一异常层级与错误码。
