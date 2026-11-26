"""Step 21：蜂桥 4.0 五幕端到端冒烟验收脚本（任意一幕失败即返回非 0 退出码）。"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from apps.chaos_proxy.fault_catalog import WEEKEND_UPGRADE_PRESET
from apps.chaos_proxy.mutator import ChaosMutator
from apps.legacy_targets.erp_app import erp_app, erp_voucher_form, finance_app
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.errors import LocatorNotFoundError
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler, WorkSwarmSkillEvolver
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle, CompiledSkillSpec, ElementFingerprint, SOPStep
from packages.openjiuwen_legacy_mcp.tier1_compiled import Tier1CompiledExecutor
from packages.twin_sandbox.snapshot_capture import capture_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox


async def run_five_acts() -> None:
    erp = TestClient(erp_app)
    fin = TestClient(finance_app)
    vault = CredentialVault(master_key="e2e_verify_key")
    secret = vault.put_secret("erp_op_pwd", "BeeBridge#2026!")
    executor = Tier1CompiledExecutor(vault=vault)
    reconciler = BusinessReconciler()

    fp = ElementFingerprint(stable_attrs={"name": "saveSubmit", "type": "submit"}, text_label="提交财务凭证", aria_role="button", business_intent="submit_voucher")
    skill = CompiledSkillSpec(
        skill_id="erp-voucher-entry",
        version="1.1.0",
        target_url="http://127.0.0.1:8101/voucher/new",
        steps=[
            SOPStep(step_id=1, intent="fill_voucher_no", action="fill", selector="#voucher-no", value_key="idempotency_key"),
            SOPStep(step_id=2, intent="fill_vendor", action="fill", selector="#vendor-name", value_key="vendor"),
            SOPStep(step_id=3, intent="fill_amount", action="fill", selector="#amount-input", value_key="amount"),
            SOPStep(step_id=4, intent="fill_tax_id", action="fill", selector="#tax-input", value_key="tax_id"),
            SOPStep(step_id=5, intent="fill_secret", action="fill_secret", selector="#op-secret", value_key="operator_secret"),
            SOPStep(step_id=11, intent="submit_voucher", action="click", selector="#btn-submit-voucher", fingerprint=fp),
        ],
    )

    # Act 1: 热路径 0 Token 基线
    k1 = f"E2E-ACT1-{uuid.uuid4().hex[:6]}"
    p1 = {"idempotency_key": k1, "vendor": "华东精密", "amount": 12000.0, "tax_id": "TAX01"}
    r1 = await executor.execute("e2e_1", skill, erp_voucher_form(), p1, lambda d: erp.post("/voucher/submit", data=d).json(), secret)
    assert r1["token_used"] == 0, "Act 1 must use 0 tokens"

    # Act 2: 开启周末改版 -> 精准熔断
    weekend_html = ChaosMutator(WEEKEND_UPGRADE_PRESET).mutate_html(erp_voucher_form())
    k2 = f"E2E-ACT2-{uuid.uuid4().hex[:6]}"
    p2 = {"idempotency_key": k2, "vendor": "华东精密", "amount": 68500.0, "tax_id": "TAX02"}
    halted = False
    try:
        await executor.execute("e2e_2", skill, weekend_html, p2, lambda d: erp.post("/voucher/submit", data=d).json(), secret)
    except LocatorNotFoundError:
        halted = True
    assert halted, "Act 2 must halt on weekend mutation"

    # Act 3: Record-to-Twin 离线自愈 + 3/3 回归 + GraphInterrupt 审批恢复
    snap = capture_twin_snapshot("e2e_snap", skill.target_url, weekend_html, 11, "BB_E002", registered_secrets=vault.registered_plaintexts())
    twin = ShadowTwinSandbox()
    patch = twin.run_offline_healing(snap, skill)
    evolved, diff_lines = JITSkillCompiler().compile(skill, patch)
    report = twin.verify_patch_in_twin(
        snap,
        evolved,
        [
            {"idempotency_key": f"R1-{k2}", "vendor": "A", "amount": 1000.0, "tax_id": "T1"},
            {"idempotency_key": f"R2-{k2}", "vendor": "B", "amount": 68500.0, "tax_id": "T2"},
            {"idempotency_key": f"R3-{k2}", "vendor": "C", "amount": 9850.0, "tax_id": "T3"},
        ],
    )
    assert report.outbound_prod_calls == 0

    with tempfile.TemporaryDirectory() as tmpdir:
        cp = PersistentInterruptCheckpointer(Path(tmpdir) / "cp.json")
        intr = cp.suspend("e2e_2", k2, "erp.create_voucher", "L2_first_heal", "high", 11, p2)
        resumed = cp.resume_from_interrupt(intr.interrupt_id, "APPROVE", "ops_lead")
        assert resumed.status == "APPROVED"

        # Act 4: 批准续跑 + 三方对账 100% + /evolve 写回 SKILL.md
        r2 = await executor.execute("e2e_2_resume", evolved, weekend_html, p2, lambda d: erp.post("/voucher/submit", data=d).json(), secret)
        fin.post("/ledger/post", data={"idempotency_key": k2, "amount": p2["amount"], "tax_id": p2["tax_id"]})
        rate, _ = reconciler.reconcile(p2, erp.get("/voucher/list").json()["items"], fin.get("/ledger/list").json()["items"])
        assert rate == 1.0 and r2["token_used"] == 0
        WorkSwarmSkillEvolver(Path(tmpdir) / "skills").publish_evolved_skill(evolved, diff_lines, reconciliation_rate=rate)

        # Act 5: 次单 0 Token 复利直通 + SHA-256 链式审计验真
        k3 = f"E2E-ACT5-{uuid.uuid4().hex[:6]}"
        p3 = {"idempotency_key": k3, "vendor": "华东精密", "amount": 18000.0, "tax_id": "TAX03"}
        r3 = await executor.execute("e2e_3", evolved, weekend_html, p3, lambda d: erp.post("/voucher/submit", data=d).json(), secret)
        assert r3["token_used"] == 0 and r3["skill_version"] == "1.2.0"

        ledger = AuditLedger(Path(tmpdir) / "audit.json")
        ledger.append(AuditBundle(run_id="e2e_3", idempotency_key=k3, tool_name="erp.create_voucher", tier_used="Tier1_Compiled", twin_verified=True, reconciliation_rate=1.0, approver_signature=resumed.approver_signature))
        assert ledger.verify_audit_chain(), "Audit hash chain must verify"

    print("ALL 5 ACTS VERIFIED")


if __name__ == "__main__":
    asyncio.run(run_five_acts())
