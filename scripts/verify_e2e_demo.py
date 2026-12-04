"""蜂桥 4.0 五幕实机端到端验收脚本（真实 Dolibarr ERP/Treasury + MariaDB + Redis 7 + 百炼 VLM）。"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.chaos_proxy.fault_catalog import WEEKEND_UPGRADE_PRESET
from apps.chaos_proxy.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_ADMIN_PASSWORD,
    DOLIBARR_ERP_URL,
    DOLIBARR_TREASURY_URL,
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    build_dolibarr_baseline_skill,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.errors import LocatorNotFoundError
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler, WorkSwarmSkillEvolver
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager, Tier1CompiledExecutor
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer
from packages.twin_sandbox.snapshot_capture import PlaywrightTrafficRecorder, capture_live_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox


async def run_five_acts() -> None:
    ensure_legacy_stack_ready(wait_seconds=25.0)
    vault = CredentialVault(master_key="e2e_verify_key")
    secret = vault.put_secret("dolibarr_pwd", DOLIBARR_ADMIN_PASSWORD)
    executor = Tier1CompiledExecutor(vault=vault, capture_screenshots=True)
    reconciler = BusinessReconciler()
    skill = build_dolibarr_baseline_skill(DOLIBARR_ERP_URL)

    k1 = f"E2E-ACT1-{uuid.uuid4().hex[:6].upper()}"
    k2 = f"E2E-ACT2-{uuid.uuid4().hex[:6].upper()}"
    k3 = f"E2E-ACT5-{uuid.uuid4().hex[:6].upper()}"

    try:
        # Act 1: 常态 Tier-1 0 Token 真实 Dolibarr ERP 热路径建单
        p1 = {"idempotency_key": k1, "vendor": "E2E-华东精密", "amount": 12000.0, "tax_id": "91330100MA28E2E01"}
        async with BrowserSessionManager(
            headless=True,
            dolibarr_login={"base_url": DOLIBARR_ERP_URL, "vault": vault, "secret_handle": secret},
        ) as page1:
            r1 = await executor.execute("e2e_act1", skill, page1, p1, secret_handle=secret)
        assert r1["token_used"] == 0, "Act 1 must use 0 tokens"
        assert query_dolibarr_records(ERP_DB_NAME, idempotency_key=k1)[0]["status"] == "POSTED"

        # Act 2: 开启真实 PlaywrightChaosInterceptor 周末大改版预设 -> 精准熔断 & 抓拍孪生快照
        chaos = PlaywrightChaosInterceptor(WEEKEND_UPGRADE_PRESET)
        p2 = {"idempotency_key": k2, "vendor": "E2E-改版大单", "amount": 68500.0, "tax_id": "91330100MA28E2E02"}
        recorder = PlaywrightTrafficRecorder()
        snap = None
        async with BrowserSessionManager(
            headless=True,
            interceptor=chaos,
            dolibarr_login={"base_url": DOLIBARR_ERP_URL, "vault": vault, "secret_handle": secret},
        ) as page2:
            recorder.attach(page2)
            halted = False
            try:
                await executor.execute("e2e_act2", skill, page2, p2, secret_handle=secret)
            except LocatorNotFoundError as exc:
                halted = True
                snap = await capture_live_twin_snapshot(
                    page2,
                    snapshot_id=f"e2e_snap_{k2}",
                    failed_step_id=int(exc.details.get("failed_step", 1)),
                    error_code=exc.code.value,
                    recorder=recorder,
                    registered_secrets=vault.registered_plaintexts(),
                )
        assert halted and snap is not None, "Act 2 must halt on weekend mutation and capture snapshot"
        assert query_dolibarr_records(ERP_DB_NAME, idempotency_key=k2) == [], "Act 2 must produce 0 prod writes on halt"

        # Act 3: Conch 隔离影子孪生 + 百炼实机自愈 + 3/3 形式化回归 + Redis GraphInterrupt 审批
        twin = ShadowTwinSandbox(healer=Tier2MultimodalHealer())
        patch = await twin.run_offline_healing(snap, skill, registered_secrets=vault.registered_plaintexts())
        evolved, diff_lines = JITSkillCompiler().compile(skill, patch)
        report = await twin.verify_patch_in_twin(
            snap,
            evolved,
            [
                {"idempotency_key": f"R1-{k2}", "vendor": "TwinA", "amount": 1000.0, "tax_id": "T1"},
                {"idempotency_key": f"R2-{k2}", "vendor": "TwinB", "amount": 68500.0, "tax_id": "T2"},
                {"idempotency_key": f"R3-{k2}", "vendor": "TwinC", "amount": 9850.0, "tax_id": "T3"},
            ],
        )
        assert report.passed_count == 3 and report.outbound_prod_calls == 0

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cp = PersistentInterruptCheckpointer(tmp / "cp.json")
            intr = await cp.asuspend("e2e_act3", k2, "erp.create_voucher", "high_amount_and_first_heal", "high", 11, p2)
            resumed = await cp.aresume_from_interrupt(intr.interrupt_id, "APPROVE", "ops_lead")
            assert resumed.status == "APPROVED"

            # Act 4: 批准续跑双库 Dolibarr ERP/Treasury + MariaDB 三方对账 + /evolve 写回 SKILL.md
            async with BrowserSessionManager(
                headless=True,
                interceptor=chaos,
                dolibarr_login={"base_url": DOLIBARR_ERP_URL, "vault": vault, "secret_handle": secret},
            ) as page_erp:
                r2 = await executor.execute("e2e_act4_erp", evolved, page_erp, p2, secret_handle=secret)
            fin_skill = build_dolibarr_baseline_skill(DOLIBARR_TREASURY_URL)
            async with BrowserSessionManager(
                headless=True,
                dolibarr_login={"base_url": DOLIBARR_TREASURY_URL, "vault": vault, "secret_handle": secret},
            ) as page_fin:
                await executor.execute("e2e_act4_fin", fin_skill, page_fin, p2, secret_handle=secret)

            rate, _ = reconciler.reconcile(
                p2,
                query_dolibarr_records(ERP_DB_NAME, idempotency_key=k2),
                query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=k2),
            )
            assert rate == 1.0 and r2["token_used"] == 0
            await WorkSwarmSkillEvolver(tmp / "skills").apublish_evolved_skill(evolved, diff_lines, reconciliation_rate=rate)

            # Act 5: 改版页面次单 0 Token 复利直通 + SHA-256 链式审计验真
            p3 = {"idempotency_key": k3, "vendor": "E2E-次单零Token复利", "amount": 18000.0, "tax_id": "91330100MA28E2E03"}
            async with BrowserSessionManager(
                headless=True,
                interceptor=chaos,
                dolibarr_login={"base_url": DOLIBARR_ERP_URL, "vault": vault, "secret_handle": secret},
            ) as page5:
                r3 = await executor.execute("e2e_act5", evolved, page5, p3, secret_handle=secret)
            assert r3["token_used"] == 0 and r3["skill_version"] == evolved.version

            ledger = AuditLedger(tmp / "audit.json")
            ledger.append(
                AuditBundle(
                    run_id="e2e_act5",
                    idempotency_key=k3,
                    tool_name="erp.create_voucher",
                    tier_used="Tier1_Compiled",
                    twin_verified=True,
                    reconciliation_rate=1.0,
                    approver_signature=resumed.approver_signature,
                )
            )
            assert ledger.verify_audit_chain(), "Audit hash chain must verify"

        print("ALL 5 REAL DOLIBARR ACTS VERIFIED")
    finally:
        delete_dolibarr_test_records([k1, k2, k3], ERP_DB_NAME)
        delete_dolibarr_test_records([k1, k2, k3], TREASURY_DB_NAME)


if __name__ == "__main__":
    asyncio.run(run_five_acts())
