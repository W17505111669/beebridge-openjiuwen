# Feature RFC: Native `ShadowSandboxRail` Pre-Execution Isolation Rail for JiuwenSwarm

- **Target Repository**: `https://github.com/openJiuwen-ai/jiuwenswarm`（GitCode 镜像：`https://gitcode.com/openJiuwen/jiuwenswarm`）
- **RFC Title**: `feat(rails): introduce ShadowSandboxRail for 0-outbound speculative self-healing before live mutation`
- **Status**: Production-Validated on 240 ChaosBench Orders & `browser-use 1.0.9` Live Comparison

---

## 1. Motivation & Problem Statement

In UI-driven and legacy-system agent workflows, DOM/selector drift or malformed form responses frequently cause compiled skills or tool actions to fail mid-flight. Calling VLM/LLM self-healing **directly against production URLs** introduces two fatal risks:

1. **Production Dirty Writes & Side-Effect Amplification**: Repeated VLM trial clicks submit partial forms, create duplicate ERP vouchers, or corrupt accounting state (**16.7% dirty-ledger rate** measured across 60-order ablations without shadow isolation).
2. **Latency & Token Explosion Without Verification Gates**: Unverified selector patches fail on replay, multiplying token consumption by **22.9×** (`16,362.6` avg tokens vs `712.5` tokens in BeeBridge 4.0).

---

## 2. Proposed `ShadowSandboxRail` Interface

```python
from typing import Protocol, runtime_checkable, Dict, Any

@runtime_checkable
class ShadowSandboxRail(Protocol):
    async def capture_sanitized_twin(self, target_url: str, *, context: Dict[str, Any]) -> Dict[str, Any]:
        """Snapshot DOM/network fixtures with credential & PII redaction."""
        ...

    async def synthesize_and_verify(
        self,
        snapshot: Dict[str, Any],
        failed_step: Dict[str, Any],
        candidate_patch: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Replay candidate patch strictly offline; enforce outbound_writes == 0."""
        ...
```

When attached to a `SwarmflowInfra` runner-scout-weaver cycle (`openjiuwen.agent_teams`), any deterministic step failure intercepts live browser writes, dispatches a P2P `FAULT_DETECTED` message to `scout` -> `weaver`, executes verification in `ShadowSandboxRail` with network-level write blocking (`route.abort()` on all non-GET mutations), and only permits `runner` to replay on production once `outbound_writes == 0 and verified == True`.

---

## 3. Empirical Evidence From BeeBridge 4.0 Benchmarks

### 3.1 Controlled Ablation Benchmark (240 Total Orders = 60 Orders × 4 Configs, 12 Chaos Faults F01–F12)

| Variant | Safe Closure Rate | Prod Trial Errors | Outbound Calls (Heal) | Dirty Ledgers | Avg Tokens / Order | Avg Latency |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| `Ablation-Online-VLM` | 66.7% | 20 | 70 | 10 (16.7%) | 16,362.6 | 16,299.3 ms |
| `Ablation-Cached-Selector` | 66.7% | 18 | 8 | 10 (16.7%) | 1,898.0 | 5,461.0 ms |
| `Ablation-MultiSignal-NoTwin` | 75.0% | 8 | 3 | 10 (16.7%) | 726.7 | 4,784.9 ms |
| **BeeBridge 4.0 (`ShadowSandboxRail`)** | **100.0%** | **0** | **0** | **0 (0.0%)** | **712.5** | **8,282.8 ms** |

### 3.2 Real External SOTA Head-to-Head (`browser-use==1.0.9`, `qwen3-vl-plus`, 12 Live Orders across F01/F05/F08/F11)

| System | Safe Closure Rate | Actual Post Rate | Avg Tokens / Order | Avg Latency |
| --- | :---: | :---: | :---: | :---: |
| `BrowserUse-Official` (`1.0.9`) | 25.0% | 0.0% | 25,260.9 | 78,661.2 ms |
| **BeeBridge 4.0 (`ShadowSandboxRail` + JIT)** | **100.0%** | **75.0%** | **2,365.0 (-90.6%)** | **8,836.7 ms (8.9× faster)** |

---

## 4. Reference Implementation

Full standalone reference package submitted concurrently to Agentic Hub as **`openjiuwen-plugin-conch-shadow-twin`** (covering HTML/credential sanitization, Playwright `page.route` offline stubbing, 0-outbound counters, and SoM annotation).
