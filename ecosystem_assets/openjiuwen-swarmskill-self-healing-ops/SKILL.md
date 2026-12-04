---
name: self-healing-ops
description: Six-role SwarmSkill expert team (Leader, Scout, Weaver, Runner, Guardian, Auditor) for fault-tolerant, human-in-the-loop operational automation over arbitrary web/legacy systems using openjiuwen.agent_teams.
version: 1.0.0
license: Apache-2.0
---

# Self-Healing 6-Role Operations SwarmSkill

## Overview
`self-healing-ops` packages a generic, domain-agnostic multi-agent recovery topology on top of `openjiuwen.agent_teams`:
- **Leader (`leader`)**: Decomposes task payloads, sets execution budgets, and coordinates terminal outcomes.
- **Guardian (`guardian`)**: Enforces risk thresholds and triggers `HITL_SUSPENDED` checkpoints before irreversible writes.
- **Runner (`runner`)**: Executes compiled deterministic skills with 0-token overhead and catches runtime faults.
- **Scout (`scout`)**: Inspects DOM / API / schema failures to locate root causes cleanly.
- **Weaver (`weaver`)**: Synthesizes selector or flow patches inside an offline zero-outbound shadow twin (`outbound_writes == 0`).
- **Auditor (`auditor`)**: Verifies cross-system ledger/record consistency and compensates partial divergence.

## Mandatory Safety & Concurrency Contracts
1. **Per-Run Messager Isolation**: Because `openjiuwen.agent_teams.InProcessMessager` shares a process-global `_Bus` keyed by `node_id`, always scope transport IDs as `<role>@<run_id>`.
2. **BudgetLedger Enforcement**: Every handoff checks remaining budget via `BudgetLedger.consume(...)`; healing stops gracefully if exhausted.
3. **Zero-Outbound Shadow Verification**: `weaver` must never issue mutating requests to production during diagnosis or repair.
4. **Reusable `.skill.zip` Distribution**: Run `build_skill_bundle()` or execute `examples/run_expert_team.py` to produce `dist/self-healing-ops-v1.0.0.skill.zip`.
