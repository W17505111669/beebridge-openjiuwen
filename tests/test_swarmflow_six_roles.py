"""任务 3 WorkSwarm 六角色消息驱动协同、ConcurrencyGovernor 槽位控制与 BudgetLedger 熔断验证。"""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import List

import pytest

from apps.chaos_proxy.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)
from packages.swarm_agents.swarmflow_entry import BeeBridgeSwarmOrchestrator

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = REPO_ROOT / "packages" / "swarm_agents" / "skills"


def assert_healed_chain(res):
    assert res["status"] == "POSTED"
    assert res["healed"] is True
    assert res["twin_passed"] == "3/3"
    assert res["reconciliation_rate"] == 1.0

    handoff_edges = [(h["from"], h["to"], h["event"]) for h in res["role_handoffs"]]
    expected_chain = [
        ("leader", "guardian", "policy_check_request"),
        ("guardian", "runner", "execute_tier1_request"),
        ("runner", "scout", "capture_twin_snapshot_request"),
        ("scout", "weaver", "heal_in_twin_request"),
        ("weaver", "guardian", "request_candidate_permit"),
        ("guardian", "runner", "replay_healed_skill_request"),
        ("runner", "scout", "read_order"),
        ("scout", "auditor", "reconcile_and_audit_request"),
        ("auditor", "leader", "request_treasury"),
        ("leader", "guardian", "permit_treasury"),
        ("guardian", "runner", "SYNC_TREASURY"),
        ("runner", "scout", "read_order"),
        ("scout", "auditor", "reconcile_and_audit_request"),
    ]
    assert handoff_edges == expected_chain, f"Unexpected handoff chain: {handoff_edges}"
    assert res["budget_spent"] > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["before_submit", "canvas_submit"])
async def test_swarmflow_six_role_message_driven_drift_heal_and_governor_release(tmp_path: Path, monkeypatch, phase) -> None:
    ensure_legacy_stack_ready(wait_seconds=25.0)
    skills_copy = tmp_path / "skills"
    shutil.copytree(SKILLS_ROOT, skills_copy)

    orch = BeeBridgeSwarmOrchestrator(
        runtime_dir=tmp_path / "rt",
        skills_root=skills_copy,
        budget_tokens=50000,
        max_workflows=1,
        redis_url="",
    )

    key = f"SW-6R-{uuid.uuid4().hex[:6].upper()}"
    created: List[str] = [key]
    try:
        if phase == "before_submit":
            # Inject a repeatable pre-submit drift only on the ERP expand link.
            from packages.openjiuwen_legacy_mcp import workflow_engine as wf
            from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch

            real_step = wf.Tier1CompiledExecutor._dispatch_step

            async def shifted(self, page, step, *args, **kwargs):
                if step.intent == "expand_more_fields" and page.url.startswith(orch.engine.erp_url.rstrip("/") + "/"):
                    await page.evaluate("""() => {
                        const link = document.querySelector('#morefieldslnk')
                        if (link) link.id = 'more_fields_v2'
                    }""")
                    if step.selector == "#morefieldslnk":
                        raise wf.LocatorNotFoundError("expand locator changed", {"failed_step": step.step_id})
                return await real_step(self, page, step, *args, **kwargs)

            async def suggestion(*args, **kwargs):
                return PlanPatch(patch_id="fixture", level="L1_locator", updated_selector="#more_fields_v2",
                                 prompt_tokens=3, completion_tokens=2, model_name="synthetic")

            monkeypatch.setattr(wf.Tier1CompiledExecutor, "_dispatch_step", shifted)
            monkeypatch.setattr(wf.ShadowTwinSandbox, "run_offline_healing", suggestion)
        res = await orch.execute_order(
            {"idempotency_key": key, "vendor": "Swarm6RoleHeal", "amount": 18600.0, "tax_id": "TAX-6R-01"},
            chaos_faults=[FaultId.F02, FaultId.F08] if phase == "canvas_submit" else [],
        )
        if phase == "canvas_submit":
            assert res["status"] in {"UNVERIFIED", "REVIEW_REQUIRED", "FAILED"}
            assert not res.get("healed")
            assert not query_dolibarr_records(ERP_DB_NAME, idempotency_key=key)
            assert not query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key)
            assert orch.infra.concurrency_governor.snapshot().active_workflows == 0
            return
        assert_healed_chain(res)
        assert orch.infra.concurrency_governor.snapshot().active_workflows == 0
        assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key)) == 1
        assert len(query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key)) == 1
    finally:
        delete_dolibarr_test_records(created, ERP_DB_NAME)
        delete_dolibarr_test_records(created, TREASURY_DB_NAME)


@pytest.mark.asyncio
async def test_swarmflow_budget_circuit_breaker_and_governor_cap(tmp_path: Path, monkeypatch) -> None:
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from packages.swarm_agents import swarmflow_entry as sw
    from packages.openjiuwen_legacy_mcp import workflow_engine as wf

    @asynccontextmanager
    async def browser(**kw):
        yield SimpleNamespace(on=lambda *_: None)

    async def read(*a, **kw):
        return wf.EvidenceRows([], complete=True)

    async def drift(self, *a, **kw):
        self.write_phase = "PRE_SUBMIT"
        raise wf.LocatorNotFoundError("Needs repair", {"failed_step": 2})

    async def capture(*a, **kw):
        return SimpleNamespace(snapshot_id="offline", som_marks=[], som_screenshot_b64="")

    drift.supports_write_gate = True
    monkeypatch.setattr(wf, "query_dolibarr_records_via_ui", read)
    monkeypatch.setattr(sw, "ensure_legacy_stack_ready", lambda *_: None)
    monkeypatch.setattr(sw, "BrowserSessionManager", browser)
    monkeypatch.setattr(sw, "capture_live_twin_snapshot", capture)
    monkeypatch.setattr(sw.Tier1CompiledExecutor, "execute", drift)
    orch = BeeBridgeSwarmOrchestrator(
        runtime_dir=tmp_path / "rt_budget",
        skills_root=SKILLS_ROOT,
        budget_tokens=0, db_oracle_mode=False,  # 只熔断需要模型的修复
        max_workflows=1,
        redis_url="",
    )
    res = await orch.execute_order(
        {"idempotency_key": "SW-BUDGET-0", "vendor": "BudgetZero", "amount": 1000.0, "tax_id": "TAX0"},
    )
    assert res["status"] == "BUDGET_EXHAUSTED"
    assert res["audit_sha256"].startswith("sha256:")
    assert orch.audit_ledger.verify_audit_chain() is True
    assert orch.infra.concurrency_governor.snapshot().active_workflows == 0

    # 验证 ConcurrencyGovernor 并发容量门控真实生效
    adm = await orch.infra.concurrency_governor.admit_workflow()
    assert adm is not None
    assert await orch.infra.concurrency_governor.admit_workflow() is None
    with pytest.raises(RuntimeError, match="ConcurrencyGovernor"):
        await orch.execute_order({"idempotency_key": "SW-CAP-1", "vendor": "CapTest", "amount": 100.0, "tax_id": "TC1"})
    await orch.infra.concurrency_governor.release_workflow(adm.ticket)
    assert orch.infra.concurrency_governor.snapshot().active_workflows == 0
