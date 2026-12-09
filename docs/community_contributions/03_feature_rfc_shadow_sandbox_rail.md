# Feature RFC：提议为 `JiuwenSwarm` 引入原生 `ShadowSandboxRail` 预执行断网自愈隔离护栏

- **目标上游仓库**：`https://github.com/openJiuwen-ai/jiuwenswarm`（GitCode 镜像：`https://gitcode.com/openJiuwen/jiuwenswarm`）
- **Issue 追踪链接**：`https://github.com/openJiuwen-ai/jiuwenswarm/issues/14405`
- **建议标题**：`feat(rails): 提议在 JiuwenSwarm 中引入 ShadowSandboxRail 预执行断网自愈隔离护栏`
- **实证状态**：已完成 240 单同底座消融实验与 `browser-use==1.0.9` 实机 SOTA 对照验证

---

## 1. 动机与行业痛点

在浏览器自动化与老旧系统（ERP/财税/报销门户）多智能体工作流中，页面 DOM/选择器漂移或表单响应畸变经常导致已编译技能或动作执行中途失败。若直接在**生产系统 URL 上唤起 VLM/LLM 在线试错自愈**，会触发两类致命生产风险：

1. **生产脏账与副作用放大**：VLM 在线反复尝试点击或提交表单，极易产生重复付款单、半截入账单或破坏账务一致性的状态（无影子隔离消融实验中，60 单实测触发 **11.7%~16.7% 跨库脏账率**）；
2. **无验证门禁导致延迟与 Token 爆炸**：未经离线验证的修复补丁在回放时反复失败，使平均 Token 消耗放大至受控自愈的 **29.5 倍**（`21,042.0 tok/单` 对比 BeeBridge 4.0 的 `712.6 tok/单`）。

---

## 2. 建议新增 `ShadowSandboxRail` 协议接口

```python
from typing import Protocol, runtime_checkable, Dict, Any

@runtime_checkable
class ShadowSandboxRail(Protocol):
    async def capture_sanitized_twin(self, target_url: str, *, context: Dict[str, Any]) -> Dict[str, Any]:
        """抓取并脱敏页面 DOM/网络快照（自动擦除 Cookie、Token 与明文凭据）。"""
        ...

    async def synthesize_and_verify(
        self,
        snapshot: Dict[str, Any],
        failed_step: Dict[str, Any],
        candidate_patch: Dict[str, Any],
    ) -> Dict[str, Any]:
        """在完全断网的影子沙箱中回放候选补丁，强制断言 outbound_writes == 0。"""
        ...
```

当该护栏接入 `SwarmflowInfra` 的 `runner-scout-weaver` 蜂群协同环（`openjiuwen.agent_teams`）时，一旦执行器捕获确定性故障，将立即阻断生产写入，通过 P2P `FAULT_DETECTED` 交由 `scout` → `weaver` 生成补丁，并在 `ShadowSandboxRail` 内启用网络级写拦截（对全部非 `GET` 写请求执行 `route.abort()`）验证；仅当满足 `outbound_writes == 0 and verified == True` 且经 `guardian` 门禁放行后，`runner` 才被允许重连生产端回放一次。

---

## 3. 实测基准与对比数据（100% 源自实跑日志）

### 3.1 同底座控制变量消融实验（240 单总规模 = 4 组配置 × 60 单，覆盖 F01–F12 故障）

| 消融配置变体 | 安全闭环率 | 愈合期生产试错次数 | 愈合期生产外发写 | 跨库脏账单数 | 单均 Token | 平均耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `Ablation-Online-VLM` | 36.7% | 46 | 91 | 7 (11.7%) | 21,042.0 | 18,817.9 ms |
| `Ablation-Cached-Selector` | 66.7% | 48 | 33 | 10 (16.7%) | 7,786.5 | 9,087.6 ms |
| `Ablation-MultiSignal-NoTwin` | 75.0% | 8 | 3 | 10 (16.7%) | 725.9 | 4,753.4 ms |
| **BeeBridge 4.0（`ShadowSandboxRail`）** | **100.0%** | **0** | **0** | **0 (0.0%)** | **712.6** | **8,193.2 ms** |

### 3.2 真实外部 SOTA 正面对比（`browser-use==1.0.9`，同用 `qwen3-vl-plus`，全 12 故障 F01–F12 共 60 单实测）

| 评测系统 | 安全闭环率 | 真实入账率 | 单均 Token 消耗 | 平均耗时 (P95) | 脏账数 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `BrowserUse-Official` (`1.0.9`, 30单) | 26.7% (8/30) | 0.0% | 29,972.7 | 76,932.3 ms (P95 90,772.4) | 1 |
| **BeeBridge 4.0（`ShadowSandboxRail` + JIT, 30单）** | **100.0% (30/30)** | **70.0%** | **1,424.4（-95.2%）** | **7,938.8 ms（P95 19,443.4, 快 9.7 倍）** | **0** |

---

## 4. 开源参考实现

配套脱敏快照生成器、Playwright `page.route()` 离线截断沙箱、0-外发计数器与 SoM 视觉标注器的独立参考插件包已整理发布为 **`ecosystem_assets/openjiuwen-plugin-conch-shadow-twin/`**，可供 `JiuwenSwarm` 护栏模块直接复用集成。

---

## English Summary

Speculative VLM self-healing directly against production systems leads to duplicate writes (`11.7%–16.7%` dirty ledgers) and `29.5×` token waste (`21,042.0` vs `712.6` tokens). We propose standardizing a `ShadowSandboxRail` protocol in `JiuwenSwarm` (`capture_sanitized_twin` + offline `synthesize_and_verify` enforcing `outbound_writes == 0`). Validated across 240 ChaosBench ablation orders and 60-order (`F01–F12`) live `browser-use==1.0.9` head-to-head runs, it cuts healing-phase production writes from `91` to `0`, eliminates dirty ledgers (`11.7%–16.7% → 0.0%`), saves `96.6%` ablation tokens (`95.2%` vs `browser-use`), and runs `9.7×` faster.
