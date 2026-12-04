"""openJiuwen 原生插件快速接入示例：3 行将无接口 Dolibarr ERP/Treasury 挂载为自愈 MCP Rail。"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
)
from packages.openjiuwen_legacy_mcp.mcp_server import BeeBridgeMCPGateway
from packages.openjiuwen_legacy_mcp.rail import build_beebridge_rail_stack


async def main() -> None:
    live = "--live" in sys.argv
    with tempfile.TemporaryDirectory() as tmpdir:
        gateway = BeeBridgeMCPGateway(runtime_dir=Path(tmpdir))
        rails = build_beebridge_rail_stack(
            skills_dir=gateway.skills_root,
            policy_engine=gateway.policy_engine,
            checkpointer=gateway.checkpointer,
            memory_store=gateway.memory_store,
            audit_ledger=gateway.audit_ledger,
            evolution_store=gateway.evolver.evolution_store,
        )
        tools = [t["tool_name"] for t in gateway.legacy_server.list_tools()]
        print("BEEBRIDGE RAILS:", {k: type(v).__name__ for k, v in rails.items()})
        print("VIRTUAL MCP TOOLS:", tools)

        if live:
            ensure_legacy_stack_ready(wait_seconds=20.0)
            key = f"QS-{uuid.uuid4().hex[:6].upper()}"
            try:
                res = await gateway.erp_create_voucher(
                    idempotency_key=key,
                    vendor="Quickstart-Dolibarr-Partner",
                    amount=12000.0,
                    tax_id="91330100MA28QS01",
                )
                print("LIVE DOLIBARR MCP RESULT:", res)
            finally:
                delete_dolibarr_test_records([key], ERP_DB_NAME)
                delete_dolibarr_test_records([key], TREASURY_DB_NAME)


if __name__ == "__main__":
    asyncio.run(main())
