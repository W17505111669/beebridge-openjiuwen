# 接入 openJiuwen 生态（agent-core + JiuwenSwarm）前后量化对比实证报告

| 评估维度 | 依托 openJiuwen 核心组件 | 无 openJiuwen（单体脚本 / 纯在线 ReAct） | 接入 openJiuwen 后（蜂桥 BeeBridge 4.0） | 实测收益 |
| :--- | :--- | :--- | :--- | :--- |
| 故障自愈后复发单均 Token 消耗 | `agent-core EvolutionStore + SkillUseRail (JIT 0-Token)` | 21,103.8 tokens/单 | 0.0 tokens/单 | **-100.0%（复发 0-Token 直通）** |
| 240 单同底座消融均单 Token 消耗 | `EvolutionStore + Conch Shadow Twin + JiuwenSwarm` | 21,042.0 tokens/单 | 712.6 tokens/单 | **-96.6%** |
| 官方 browser-use 1.0.9 外部 SOTA 正面对照（30 单/组，F01–F12） | `JiuwenSwarm SwarmflowInfra + Conch + Tier-1` | 安全闭环 26.7% · 29,972.7 tok · 均值 76,932.3ms (P95 90,772.4ms) | 安全闭环 100.0% · 1,424.4 tok · 均值 7,938.8ms (P95 19,443.4ms) | **闭环 +73.3pp · 省 95.2% Token · 提速 9.7x** |
| 高危业务中断（>=50,000）断点恢复能力 | `agent-core PersistenceCheckpointer(RedisKVStore) + GraphInterrupt` | 内存挂起，进程重启即丢失中断上下文（0% 恢复） | Redis 7 AOF 双写持久化，跨进程重启 100% 恢复放行/驳回 | **0% -> 100% 持久化断点续跑** |
| 跨系统一致性与脏账控制率 | `JiuwenSwarm 6 角色 P2P (Guardian + Auditor Saga)` | 11.7%（7/60 单产生双库不一致脏账） | 0.0%（0/60 脏账，10/10 故障单精确补偿冲销） | **-11.7pp（100% 消除脏账）** |
| 团队并发治理与 Token 预算熔断 | `JiuwenSwarm BudgetLedger + ConcurrencyGovernor + Playwright Semaphore` | 无 Token 上限与并发闸门，异常循环易打爆额度与内存 | 50,000 Token 硬预算 + MAX_CONCURRENT_BROWSERS 信号量防爆 | **压测 1082 请求 0 错误 / 0 Chromium 残留** |
| 第二套异构无 API 老系统接入成本 | `FastMCP Tool Catalog + 声明式 TargetSystemProfile 适配器` | 手工编写上千行强耦合页面脚本与登录爬虫 | 仅 18 行 / 34 行声明式 JSON Profile 热注册 MCP Tool | **零核心改码跨技术栈泛化** |
