# openjiuwen-swarmskill-self-healing-ops

Reusable **6-role SwarmSkill** built natively on `openjiuwen.agent_teams` (`TeamSpec`, `TeamMemberSpec`, `SwarmflowInfra`, `ConcurrencyGovernor`, `BudgetLedger`, `InProcessMessager`).

Zero application-specific coupling: bring your own deterministic runner hook, shadow verifier hook, and risk policy callback for any legacy ERP, CRM, HR, ticketing, or portal workflow.

## Architecture (6 Roles + P2P `InProcessMessager`)

1. `leader` — orchestrates workflow admission & `BudgetLedger`
2. `guardian` — evaluates risk gates & HITL pauses before live mutations
3. `runner` — runs 0-token compiled path and detects runtime selector/schema faults
4. `scout` — inspects fault signals & builds minimal diagnostic context
5. `weaver` — repairs & verifies candidate patches in zero-outbound shadow sandbox
6. `auditor` — checks final cross-system consistency and runs deterministic compensation

## Quickstart

```bash
python examples/run_expert_team.py
pytest tests/test_swarmskill_ops.py -v
```

## Programmatic Bundle

Call `openjiuwen_swarmskill_ops.build_skill_bundle()` to generate `dist/self-healing-ops-v1.0.0.skill.zip` containing `SKILL.md`, `team_spec.yaml`, `handoff_protocol.json`, `budget_policy.yaml`, and `manifest.json`.
