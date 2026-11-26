# 蜂桥 BeeBridge 4.0 · 175 秒一镜到底 DEMO 演示分镜脚本（Step 22）

| 时间段 | 时长 | 画面与操作动作 | 右上角 openJiuwen 组件字幕 | 配音要点 |
| :--- | :--- | :--- | :--- | :--- |
| 00:00–00:20 | 20s | 传统固定选择器脚本在周末改版的老 ERP 上直接报错中断 | `传统 RPA 痛点对照` | 点明核心死穴：老系统无 API、改版即死、纯 Agent 烧 Token 且不敢在生产在线试错。 |
| 00:20–00:45 | 25s | WorkSwarm 调用 `erp.create_voucher`，Tier 1 0 Token 1.7 秒入账，列表页回查 100% | `Legacy-to-MCP · Tier 1 0 Token` | 展示常态热路径：无需改老系统源码，标准 MCP 调用 0 Token 秒级直通。 |
| 00:45–01:25 | 40s | 一键注入周末改版（F01+F05+F07），生产余量 0.06 精准熔断，切入 Conch 影子孪生离线 11→14 步自愈 + 3/3 回归 | `Record-to-Twin · Conch 沙箱 · weaver×3` | 强调生产零在线试错：所有探索与 3 组边界回归均在隔离影子孪生完成。 |
| 01:25–02:05 | 40s | `GraphInterrupt` 挂起至 Redis，点击「批准·断点续跑」完成入账并验真 SHA-256 审计包；快切演示「驳回触发 Saga 冲销」 | `GraphInterrupt · Redis · Saga 冲销` | 展示金融级边界：高风险必签批、驳回零脏账、每笔业务可验真。 |
| 02:05–02:55 | 50s | `/evolve` 写回 `SKILL.md v1.2.0`，次单在改版页重归 0 Token；展示 `LegacyUI-ChaosBench` 12 类跑分榜单与商业闭环 | `JIT /evolve · Auto Harness 12 类跑分` | 用实测铁数据收尾：99%+ 成功率、0 错账、0 生产试错、次单 0 Token。 |
