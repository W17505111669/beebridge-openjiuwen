"""蜂桥 BeeBridge 4.0 全栈 4 条核心链路实机冒烟脚本（退出码 0 代表全量通过）。"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from apps.chaos_proxy.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.openjiuwen_legacy_mcp.workflow_engine import BeeBridgeWorkflowEngine


async def run_competition_smoke() -> None:
    ensure_legacy_stack_ready(wait_seconds=25.0)
    k_c1 = f"SMOKE-C1-{uuid.uuid4().hex[:6].upper()}"
    k_c1_r = f"SMOKE-C1R-{uuid.uuid4().hex[:6].upper()}"
    k_c2 = f"SMOKE-C2-{uuid.uuid4().hex[:6].upper()}"
    k_c3 = f"SMOKE-C3-{uuid.uuid4().hex[:6].upper()}"
    k_c4 = f"SMOKE-C4-{uuid.uuid4().hex[:6].upper()}"

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            skills_dir = tmp / "skills"
            shutil.copytree(ROOT / "packages" / "swarm_agents" / "skills", skills_dir)

            engine = BeeBridgeWorkflowEngine(runtime_dir=tmp / "rt1", skills_root=skills_dir)

            # 链路 1: F02+F08 自愈 -> Twin 0 生产外发 / 3-3 回归 -> JIT -> 复发 0 Token
            r1 = await engine.execute_order(
                {"idempotency_key": k_c1, "vendor": "Smoke-Heal-1", "amount": 15800.0, "tax_id": "91330100MA28SM1"},
                chaos_faults=[FaultId.F02, FaultId.F08],
            )
            assert r1["status"] == "POSTED" and r1["healed"] is True
            assert r1["outbound_prod_calls"] == 0, "Twin must issue 0 outbound prod calls"
            assert r1["twin_passed"] == "3/3"

            r1_repeat = await engine.execute_order(
                {"idempotency_key": k_c1_r, "vendor": "Smoke-Heal-2", "amount": 16800.0, "tax_id": "91330100MA28SM1"},
                chaos_faults=[FaultId.F02, FaultId.F08],
            )
            assert r1_repeat["status"] == "POSTED" and r1_repeat["token_used"] == 0, "Repeat order must use 0 tokens"
            print("[CHAIN 1 PASS] F02+F08 Shadow Twin 0-prod-call heal & 0-token replay verified.")

            # 链路 2: Redis 持久化 GraphInterrupt 跨实例重启恢复 -> 批准放行双库落账
            p2 = {"idempotency_key": k_c2, "vendor": "Smoke-HITL-Vendor", "amount": 68500.0, "tax_id": "91330100MA28SM2"}
            r2_susp = await engine.execute_order(p2)
            assert r2_susp["status"] == "PENDING_APPROVAL"
            intr_id = r2_susp["interrupt_id"]
            assert query_dolibarr_records(ERP_DB_NAME, idempotency_key=k_c2) == []

            reloaded_cp = PersistentInterruptCheckpointer(tmp / "rt1" / "interrupts.json")
            reloaded = await reloaded_cp.aget(intr_id)
            assert reloaded.status == "PENDING"
            await reloaded_cp.aresume_from_interrupt(intr_id, "APPROVE", "smoke_reviewer")

            r2_done = await engine.execute_order(p2, approved_interrupt_id=intr_id)
            assert r2_done["status"] == "POSTED"
            assert query_dolibarr_records(ERP_DB_NAME, idempotency_key=k_c2)[0]["status"] == "POSTED"
            assert query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=k_c2)[0]["status"] == "POSTED"
            print("[CHAIN 2 PASS] Persistent Redis GraphInterrupt survive & resume verified.")

            # 链路 3: F12 跨库篡改触发 Saga 逆序冲销 + SHA-256 哈希链校验
            r3 = await engine.execute_order(
                {"idempotency_key": k_c3, "vendor": "Smoke-F12-Vendor", "amount": 22000.0, "tax_id": "91330100MA28SM3"},
                chaos_faults=[FaultId.F12],
            )
            assert r3["status"] == "ROLLED_BACK"
            assert [r for r in query_dolibarr_records(ERP_DB_NAME, idempotency_key=k_c3) if r["status"] == "POSTED"] == []
            assert [r for r in query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=k_c3) if r["status"] == "POSTED"] == []
            assert engine.audit_ledger.verify_audit_chain() is True
            print("[CHAIN 3 PASS] F12 Cross-DB mismatch Saga rollback & SHA-256 chain verified.")

        # 链路 4: 官方 MCP SDK stdio 互操作 + 幂等重放
        server_params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "packages.openjiuwen_legacy_mcp.mcp_server", "--transport", "stdio"],
            cwd=str(ROOT),
        )
        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                names = {t.name for t in tools_resp.tools}
                assert {"erp.create_voucher", "erp.void_voucher", "finance.reconcile_ledger"}.issubset(names)

                call1 = await session.call_tool(
                    "erp.create_voucher",
                    {"idempotency_key": k_c4, "vendor": "Smoke-MCP-Stdio", "amount": 11200.0, "tax_id": "91330100MA28SM4"},
                )
                d1 = json.loads(call1.content[0].text)
                assert d1["status"] == "POSTED"

                call2 = await session.call_tool(
                    "erp.create_voucher",
                    {"idempotency_key": k_c4, "vendor": "Smoke-MCP-Stdio", "amount": 11200.0, "tax_id": "91330100MA28SM4"},
                )
                d2 = json.loads(call2.content[0].text)
                assert d2.get("idempotent_replay") is True
                print("[CHAIN 4 PASS] Official MCP SDK stdio list_tools & idempotent_replay verified.")

        print("ALL 4 COMPETITION SMOKE CHAINS PASSED!")
    finally:
        delete_dolibarr_test_records([k_c1, k_c1_r, k_c2, k_c3, k_c4], ERP_DB_NAME)
        delete_dolibarr_test_records([k_c1, k_c1_r, k_c2, k_c3, k_c4], TREASURY_DB_NAME)


if __name__ == "__main__":
    asyncio.run(run_competition_smoke())
