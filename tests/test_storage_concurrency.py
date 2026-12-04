"""并发线程安全压测：验证 AuditLedger、ExternalMemoryStore 与 PersistentInterruptCheckpointer 的原子锁保护。"""
from __future__ import annotations

import concurrent.futures
import tempfile
import unittest
from pathlib import Path

from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle


class StorageConcurrencyTests(unittest.TestCase):
    def test_concurrent_audit_ledger_memory_and_checkpointer(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            ledger = AuditLedger(root / "audit_ledger.json")
            memory = ExternalMemoryStore(fail_threshold=200, store_path=root / "external_memory.json")
            cp = PersistentInterruptCheckpointer(root / "interrupts.json", redis_url="")

            def _worker(worker_idx: int) -> int:
                for j in range(10):
                    key = f"CONC-{worker_idx}-{j}"
                    ledger.append(
                        AuditBundle(
                            run_id=f"run_{worker_idx}_{j}",
                            idempotency_key=key,
                            tool_name="erp.create_voucher",
                            tier_used="Tier1_Compiled",
                            twin_verified=True,
                            reconciliation_rate=1.0,
                            approver_signature="auto_policy_allow",
                        )
                    )
                    memory.record_outcome(
                        signature=f"sig:{worker_idx % 3}",
                        skill_id="dolibarr-erp-sync",
                        fault_type="NONE",
                        success=True,
                    )
                    rec = cp.suspend(
                        run_id=f"run_{worker_idx}_{j}",
                        idempotency_key=key,
                        tool_name="erp.create_voucher",
                        reason="concurrency test",
                        risk_level="high",
                        step_index=11,
                        payload={"idempotency_key": key, "amount": 60000.0},
                    )
                    cp.resume_from_interrupt(rec.interrupt_id, "APPROVE", f"tester_{worker_idx}", "ok")
                return 10

            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
                totals = list(pool.map(_worker, range(10)))

            self.assertEqual(sum(totals), 100)
            bundles = ledger.list_bundles()
            self.assertEqual(len(bundles), 100)
            self.assertTrue(ledger.verify_audit_chain())
            self.assertEqual(sum(e.hits for e in memory.list_all()), 100)

            all_recs = cp._load()
            self.assertEqual(len(all_recs), 100)
            self.assertTrue(all(r["status"] == "APPROVED" for r in all_recs.values()))


if __name__ == "__main__":
    unittest.main()
