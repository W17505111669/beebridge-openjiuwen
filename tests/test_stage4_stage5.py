"""Step 14–19 全量集成测试：GraphInterrupt 重启恢复、真实 Dolibarr Saga 冲销、F12 对账拦错、经验隔离、SHA-256 篡改检测与控制面 API。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from apps.ops_console.backend.api import app as console_app
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.compensation import Creation, VoidPlan
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_ADMIN_PASSWORD,
    DOLIBARR_ERP_URL,
    DOLIBARR_TREASURY_URL,
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    build_dolibarr_baseline_skill,
    extract_card_url_from_receipt,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
    void_dolibarr_record,
)
from packages.openjiuwen_legacy_mcp.errors import ReconciliationFailedError
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler, SagaCompensator
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer, PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager, Tier1CompiledExecutor
from packages.swarm_agents.swarmflow_entry import load_swarm_topology


class TestStage4And5(unittest.TestCase):
    def test_swarm_topology_has_six_roles(self) -> None:
        topo = load_swarm_topology()
        self.assertEqual(set(topo["roles"].keys()), {"leader", "scout", "weaver", "runner", "guardian", "auditor"})
        self.assertTrue(topo["progressive_tool_exposure"])

    def test_hitl_interrupt_survives_process_restart(self) -> None:
        policy = PolicyEngine(high_amount_threshold=50000.0)
        self.assertEqual(policy.evaluate("dolibarr.create_thirdparty", amount=68500.0), "ask")
        self.assertEqual(policy.evaluate("erp.drop_ledger", amount=10.0), "deny")
        self.assertEqual(policy.evaluate("dolibarr.create_thirdparty", amount=1200.0), "allow")

        with tempfile.TemporaryDirectory() as tmpdir:
            store = Path(tmpdir) / "interrupts.json"
            cp1 = PersistentInterruptCheckpointer(store)
            rec = cp1.suspend(
                run_id="run_restart_1",
                idempotency_key="DOLI-RST-001",
                tool_name="dolibarr.create_thirdparty",
                reason="amount >= 50000",
                risk_level="high",
                step_index=11,
                payload={"amount": 68500.0},
            )
            del cp1

            cp2 = PersistentInterruptCheckpointer(store)
            restored = cp2.get(rec.interrupt_id)
            self.assertEqual(restored.status, "PENDING")
            resumed = cp2.resume_from_interrupt(rec.interrupt_id, "APPROVE", "ops_lead")
            self.assertEqual(resumed.status, "APPROVED")
            self.assertIn("ops_lead_sha256_", resumed.approver_signature)

    def test_real_dolibarr_saga_compensation_f11_and_reconcile_f12(self) -> None:
        proc = ensure_legacy_stack_ready()
        if proc is not None:
            self.addCleanup(proc.terminate)
        vault = CredentialVault(master_key="stage4_5_doli_key")
        secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
        executor = Tier1CompiledExecutor(vault=vault, capture_screenshots=False)

        key_f11 = f"SAGA-F11-{uuid.uuid4().hex[:6]}"
        key_f12 = f"RECON-F12-{uuid.uuid4().hex[:6]}"

        async def _submit(url: str, key: str, amount: float, tax_id: str) -> str:
            skill = build_dolibarr_baseline_skill(url)
            async with BrowserSessionManager(
                headless=True,
                dolibarr_login={"base_url": url, "vault": vault, "secret_handle": secret},
            ) as page:
                res = await executor.execute(
                    run_id=f"s45_{key}",
                    skill=skill,
                    page=page,
                    payload={"idempotency_key": key, "vendor": f"Corp_{key}", "amount": amount, "tax_id": tax_id},
                    secret_handle=secret,
                )
                self.assertIn("POSTED:", res["receipt_text"])
                return extract_card_url_from_receipt(res["receipt_text"])

        try:
            # F11：Dolibarr ERP 真实浏览器建单 -> 模拟下游 Treasury HTTP 500 -> Saga 真实冲销 MariaDB llx_societe status=0
            self.assertEqual(query_dolibarr_records(ERP_DB_NAME, key_f11), [])
            receipt = asyncio.run(_submit(DOLIBARR_ERP_URL, key_f11, 55000.0, "TAX11"))
            created = query_dolibarr_records(ERP_DB_NAME, key_f11)
            self.assertEqual(len(created), 1)
            self.assertEqual(created[0]["status"], "POSTED")
            rid = str(created[0]["rowid"])
            self.assertEqual(receipt, f"{DOLIBARR_ERP_URL}/societe/card.php?socid={rid}")
            # This simulated downstream failure is known to precede any treasury dispatch.
            self.assertEqual(query_dolibarr_records(TREASURY_DB_NAME, key_f11), [])
            order = dict(idempotency_key=key_f11, vendor=f"Corp_{key_f11}", amount=55000.0, tax_id="TAX11")
            plan = VoidPlan(f"s45_{key_f11}", key_f11, order["vendor"], 5500000, "TAX11",
                            (Creation("erp", ERP_DB_NAME, rid),), True)
            with tempfile.TemporaryDirectory() as approvals:
                def claim(proof):
                    self.assertEqual(proof, plan)
                    (Path(approvals) / "consumed").touch(exist_ok=False)
                    return True

                authority = SimpleNamespace(lookup=lambda key: plan if key == key_f11 else None, consume=claim)
                saga = SagaCompensator.prepare(authority, plan.run_id, order, {"erp": ERP_DB_NAME}, {"erp": created})
                action = saga.authorize({"erp": created})

                async def void(item):
                    return void_dolibarr_record(item.source, key_f11, reason="F11 downstream Dolibarr Treasury 500",
                                                rowid=item.rowid, expected=order)

                asyncio.run(saga.attempt(action, void))
                rb = saga.steps
                self.assertEqual(saga.verdict({"erp": query_dolibarr_records(ERP_DB_NAME, key_f11)}), "ROLLED_BACK")
                self.assertEqual(rb[0]["result"]["affected"], 1)
                self.assertEqual(rb[0]["result"]["rowid"], rid)
            self.assertEqual(rb[0]["result"]["status"], "VOIDED")
            self.assertEqual(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key_f11)[0]["status"], "VOIDED")

            # F12：ERP 与 Treasury 双库核定金额不一致 -> BusinessReconciler 三方对账精准拦截
            asyncio.run(_submit(DOLIBARR_ERP_URL, key_f12, 900.0, "TAX12"))
            asyncio.run(_submit(DOLIBARR_TREASURY_URL, key_f12, 1000.0, "TAX12"))
            reconciler = BusinessReconciler()
            self.assertEqual(query_dolibarr_records(ERP_DB_NAME, key_f12)[0]["amount"], 900.0)
            self.assertEqual(query_dolibarr_records(TREASURY_DB_NAME, key_f12)[0]["amount"], 1000.0)
            with self.assertRaises(ReconciliationFailedError) as failure:
                reconciler.reconcile(
                    expected={"idempotency_key": key_f12, "vendor": f"Corp_{key_f12}", "amount": 1000.0, "tax_id": "TAX12"},
                    erp_rows=query_dolibarr_records(ERP_DB_NAME, idempotency_key=key_f12),
                    finance_rows=query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key_f12),
                )
            self.assertEqual(failure.exception.details["status"], "REVIEW_REQUIRED")
        finally:
            delete_dolibarr_test_records([key_f11, key_f12], ERP_DB_NAME)
            delete_dolibarr_test_records([key_f11, key_f12], TREASURY_DB_NAME)

    def test_experience_quarantine_and_audit_hash_chain_tamper_detection(self) -> None:
        mem = ExternalMemoryStore(fail_threshold=2)
        mem.record_outcome("sig_1", "dolibarr-erp-sync", "F07", success=False)
        self.assertTrue(mem.is_usable("sig_1"))
        mem.record_outcome("sig_1", "dolibarr-erp-sync", "F07", success=False)
        self.assertFalse(mem.is_usable("sig_1"))
        self.assertEqual(len(mem.list_quarantined()), 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            lp = Path(tmpdir) / "ledger.json"
            ledger = AuditLedger(lp)
            ledger.append(AuditBundle(run_id="r1", idempotency_key="K1", tool_name="dolibarr.create_thirdparty", tier_used="Tier1", twin_verified=True, reconciliation_rate=1.0))
            ledger.append(AuditBundle(run_id="r2", idempotency_key="K2", tool_name="dolibarr.create_thirdparty", tier_used="Tier1", twin_verified=True, reconciliation_rate=1.0))
            self.assertTrue(ledger.verify_audit_chain())

            raw = json.loads(lp.read_text(encoding="utf-8"))
            raw[0]["reconciliation_rate"] = 0.5
            lp.write_text(json.dumps(raw), encoding="utf-8")
            self.assertFalse(ledger.verify_audit_chain())

    def test_ops_console_api(self) -> None:
        from starlette.websockets import WebSocketDisconnect
        from apps.ops_console.backend import api as console_api

        client = TestClient(console_app)
        # 公共健康探针 & 前端入口可读
        health = client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")
        self.assertTrue(health.json()["auth_required"])
        self.assertEqual(client.get("/").status_code, 200)

        # 全接口零死角鉴权：所有敏感读接口与写接口未鉴权均必须返回 401
        for read_path in (
            "/api/overview",
            "/api/ledger/live",
            "/api/skills/current",
            "/api/approvals",
            "/api/audit/verify",
            "/api/audit/bundles",
            "/api/bench/results",
            "/api/benchmarks",
        ):
            self.assertEqual(client.get(read_path).status_code, 401, f"Expected 401 on {read_path}")

        self.assertEqual(client.post("/api/mcp/trigger", json={}).status_code, 401)
        self.assertEqual(client.post("/api/scenarios/A").status_code, 401)
        self.assertEqual(client.post("/api/chaos/reset").status_code, 401)
        self.assertEqual(client.post("/api/metrics/reset").status_code, 401)
        self.assertEqual(client.post("/api/approvals/INT-NONE/resume", json={"decision": "APPROVE"}).status_code, 401)

        # 未鉴权 WS /ws/events 必须被 4401 关闭且绝不推送 init 状态快照
        with self.assertRaises(WebSocketDisconnect) as ws_err:
            with client.websocket_connect("/ws/events") as ws:
                ws.receive_json()
        self.assertEqual(ws_err.exception.code, 4401)

        # 携带正确 X-API-Key / Bearer Token 放行所有 HTTP 与 WS，且 CORS 白名单精准匹配
        api_key = console_api._get_console_api_key()
        resp = client.get("/api/overview", headers={"X-API-Key": api_key})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data["swarm_roles"]), 6)
        self.assertTrue(data["audit_chain_valid"])

        self.assertEqual(client.get("/api/auth/verify", headers={"X-API-Key": api_key}).status_code, 200)
        self.assertEqual(client.post("/api/chaos/reset", headers={"Authorization": f"Bearer {api_key}"}).status_code, 200)
        self.assertEqual(client.post("/api/metrics/reset", headers={"X-API-Key": api_key}).status_code, 200)

        with client.websocket_connect(f"/ws/events?api_key={api_key}") as ws_auth:
            init_msg = ws_auth.receive_json()
            self.assertEqual(init_msg["event_type"], "init")

        allowed_cors = client.get("/api/overview", headers={"Origin": "http://127.0.0.1:8100", "X-API-Key": api_key})
        self.assertEqual(allowed_cors.headers.get("access-control-allow-origin"), "http://127.0.0.1:8100")
        blocked_cors = client.get("/api/overview", headers={"Origin": "https://evil.example.com", "X-API-Key": api_key})
        self.assertIsNone(blocked_cors.headers.get("access-control-allow-origin"))


if __name__ == "__main__":
    unittest.main()
