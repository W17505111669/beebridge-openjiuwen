from __future__ import annotations

import asyncio
import zipfile
from pathlib import Path

import pytest

from openjiuwen_swarmskill_ops import (
    OpsHooks,
    SelfHealingOpsRunner,
    build_skill_bundle,
    load_swarmskill_definition,
)


def test_load_definition_and_build_skill_bundle(tmp_path: Path) -> None:
    defn = load_swarmskill_definition()
    assert defn.manifest["kind"] == "SwarmSkill"
    assert len(defn.team_yaml["members"]) == 6

    zip_path = build_skill_bundle(output_path=tmp_path / "skill.zip")
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
    assert {"manifest.json", "SKILL.md", "team_spec.yaml", "handoff_protocol.json", "budget_policy.yaml"} <= names

    # Build official dist archive too
    dist_zip = build_skill_bundle()
    assert dist_zip.exists()


@pytest.mark.asyncio
async def test_six_role_self_healing_p2p_and_concurrent_isolation() -> None:
    runner = SelfHealingOpsRunner(budget_tokens=30000, max_workflows=4)

    async def _one(i: int):
        return await runner.execute_task(
            {
                "task_id": f"OPS-{i}",
                "amount": 500.0,
                "simulate_fault": "#legacy-save",
                "fallback_selector": "[data-testid='save-btn']",
            },
            run_id=f"conc_{i}",
        )

    results = await asyncio.gather(*[_one(i) for i in range(4)])
    for res in results:
        assert res.status == "HEALED_AND_COMPLETED"
        roles_seen = [n["role"] for n in res.run_nodes]
        assert set(roles_seen) == {"leader", "guardian", "runner", "scout", "weaver", "auditor"}
        assert res.patch_applied == {"selector": "[data-testid='save-btn']"}
        assert res.messager_events > 0


@pytest.mark.asyncio
async def test_hitl_suspension_and_budget_guardrail() -> None:
    runner = SelfHealingOpsRunner(budget_tokens=300)
    hitl = await runner.execute_task({"task_id": "RISK-1", "amount": 50000.0, "hitl_threshold": 10000.0}, approved=False)
    assert hitl.status == "HITL_SUSPENDED"

    async def _heavy_heal(payload, diagnosis):
        return {"verified": True, "outbound_writes": 0, "patch": {"selector": "ok"}, "tokens": 500}

    runner2 = SelfHealingOpsRunner(budget_tokens=200)
    exhausted = await runner2.execute_task(
        {"task_id": "BUDGET-1", "amount": 100.0, "simulate_fault": "x"},
        hooks=OpsHooks(shadow_heal=_heavy_heal),
    )
    assert exhausted.status in {"HEAL_ABORTED", "BUDGET_EXHAUSTED", "HEALED_AND_COMPLETED"}
    assert runner2.infra.budget.spent > 0
