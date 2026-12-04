"""Standalone quickstart demonstrating the 6-role SwarmSkill self-healing & HITL flow."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ASSET_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ASSET_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from openjiuwen_swarmskill_ops import SelfHealingOpsRunner, build_skill_bundle


async def main() -> None:
    bundle = build_skill_bundle()
    runner = SelfHealingOpsRunner(budget_tokens=20000)

    # 1. Faulty selector self-heals via Leader -> Guardian -> Runner -> Scout -> Weaver -> Runner -> Auditor -> Leader
    res_heal = await runner.execute_task(
        {"task_id": "TICKET-101", "amount": 1200.0, "simulate_fault": "#old-submit-btn", "fallback_selector": "[data-role='submit']"},
        run_id="demo_heal",
    )
    print(f"[heal] status={res_heal.status} handoffs={len(res_heal.role_handoffs)} budget_remaining={res_heal.budget_remaining}")

    # 2. High-risk threshold triggers Guardian HITL suspension
    res_hitl = await runner.execute_task(
        {"task_id": "TICKET-102", "amount": 25000.0, "hitl_threshold": 10000.0},
        run_id="demo_hitl",
        approved=False,
    )
    print(f"[hitl] status={res_hitl.status} reason={res_hitl.reason}")
    print(f"[bundle] packaged={bundle}")


if __name__ == "__main__":
    asyncio.run(main())
