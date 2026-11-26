"""Step 14–19 全量单元测试：GraphInterrupt 重启恢复、Saga 冲销、F12 对账拦错、经验隔离、SHA-256 篡改检测与控制面 API。"""
import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from apps.legacy_targets.erp_app import erp_app, finance_app
from apps.ops_console.backend.api import app as console_app
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.errors import ReconciliationFailedError
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler, SagaCompensator
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer, PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from packages.swarm_agents.swarmflow_entry import load_swarm_topology


class TestStage4And5(unittest.TestCase):
    def test_swarm_topology_has_six_roles(self) -> None:
        topo = load_swarm_topology()
        self.assertEqual(set(topo["roles"].keys()), {"leader", "scout", "weaver", "runner", "guardian", "auditor"})
        self.assertTrue(topo["progressive_tool_exposure"])

    def test_hitl_interrupt_survives_process_restart(self) -> None:
        policy = PolicyEngine(high_amount_threshold=50000.0)
        self.assertEqual(policy.evaluate("erp.create_voucher", amount=68500.0), "ask")
        self.assertEqual(policy.evaluate("erp.drop_ledger", amount=10.0), "deny")
        self.assertEqual(policy.evaluate("erp.create_voucher", amount=1200.0), "allow")

        with tempfile.TemporaryDirectory() as tmpdir:
            store = Path(tmpdir) / "interrupts.json"
            cp1 = PersistentInterruptCheckpointer(store)
            rec = cp1.suspend(
                run_id="run_restart_1",
                idempotency_key="VCH-RST-001",
                tool_name="erp.create_voucher",
                reason="amount >= 50000",
                risk_level="high",
                step_index=11,
                payload={"amount": 68500.0},
            )
            del cp1  # 模拟后端进程重启销毁内存对象

            cp2 = PersistentInterruptCheckpointer(store)
            restored = cp2.get(rec.interrupt_id)
            self.assertEqual(restored.status, "PENDING")
            resumed = cp2.resume_from_interrupt(rec.interrupt_id, "APPROVE", "ops_lead")
            self.assertEqual(resumed.status, "APPROVED")
            self.assertIn("ops_lead_sha256_", resumed.approver_signature)

    def test_saga_compensation_f11_and_reconcile_f12(self) -> None:
        erp_client = TestClient(erp_app)
        fin_client = TestClient(finance_app)

        # F11：ERP 建单成功，财务系统模拟 500 -> Saga 逆向冲销 ERP 单据
        key_f11 = "VCH-SAGA-F11"
        erp_client.post("/voucher/submit", data={"idempotency_key": key_f11, "vendor": "华东", "amount": 55000.0, "tax_id": "TAX11"})
        saga = SagaCompensator()
        saga.record_step("erp.create_voucher", lambda: erp_client.post("/voucher/void", data={"idempotency_key": key_f11, "reason": "F11 downstream 500"}).json())
        rb = saga.rollback_all("downstream_500")
        self.assertEqual(rb[0]["result"]["status"], "VOIDED")

        # F12：前端提示成功但后端金额被静默篡改 -> 三方对账精准拦截
        key_f12 = "VCH-RECON-F12"
        erp_client.post("/voucher/submit", data={"idempotency_key": key_f12, "vendor": "华东", "amount": 900.0, "tax_id": "TAX12"})
        fin_client.post("/ledger/post", data={"idempotency_key": key_f12, "amount": 1000.0, "tax_id": "TAX12"})
        reconciler = BusinessReconciler()
        with self.assertRaises(ReconciliationFailedError):
            reconciler.reconcile(
                expected={"idempotency_key": key_f12, "amount": 1000.0, "tax_id": "TAX12"},
                erp_rows=erp_client.get("/voucher/list").json()["items"],
                finance_rows=fin_client.get("/ledger/list").json()["items"],
            )

    def test_experience_quarantine_and_audit_hash_chain_tamper_detection(self) -> None:
        mem = ExternalMemoryStore(fail_threshold=2)
        mem.record_outcome("sig_1", "erp-voucher-entry", "F07", success=False)
        self.assertTrue(mem.is_usable("sig_1"))
        mem.record_outcome("sig_1", "erp-voucher-entry", "F07", success=False)
        self.assertFalse(mem.is_usable("sig_1"))
        self.assertEqual(len(mem.list_quarantined()), 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            lp = Path(tmpdir) / "ledger.json"
            ledger = AuditLedger(lp)
            ledger.append(AuditBundle(run_id="r1", idempotency_key="K1", tool_name="erp.create_voucher", tier_used="Tier1", twin_verified=True, reconciliation_rate=1.0))
            ledger.append(AuditBundle(run_id="r2", idempotency_key="K2", tool_name="erp.create_voucher", tier_used="Tier1", twin_verified=True, reconciliation_rate=1.0))
            self.assertTrue(ledger.verify_audit_chain())

            # 篡改第 1 条记录的 1 个字段 -> 整条哈希链验真必须失败
            raw = json.loads(lp.read_text(encoding="utf-8"))
            raw[0]["reconciliation_rate"] = 0.5
            lp.write_text(json.dumps(raw), encoding="utf-8")
            self.assertFalse(ledger.verify_audit_chain())

    def test_ops_console_api(self) -> None:
        client = TestClient(console_app)
        resp = client.get("/api/overview")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data["swarm_roles"]), 6)
        self.assertTrue(data["audit_chain_valid"])
        self.assertEqual(client.get("/").status_code, 200)


if __name__ == "__main__":
    unittest.main()
