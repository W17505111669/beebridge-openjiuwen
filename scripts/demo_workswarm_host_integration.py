"""WorkSwarm 宿主机协同演练闭环：官方 MCP Client -> stdio FastMCP -> BeeBridgeSwarmOrchestrator -> /evolve_list & .skill.zip 分发包。"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from openjiuwen.agent_evolving.checkpointing.evolution_store import EvolutionStore

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.jit_compiler import WorkSwarmSkillEvolver


async def main() -> None:
    ensure_legacy_stack_ready(wait_seconds=25.0)
    order_key = f"WS-HOST-{uuid.uuid4().hex[:6].upper()}"
    created_keys = [order_key]

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tmp_skills = tmp / "skills"
            shutil.copytree(ROOT / "packages" / "swarm_agents" / "skills", tmp_skills)

            # 1. WorkSwarm 宿主机 MCP Client 通过 stdio 接入开启 F02+F08 混沌的官方 FastMCP 网关（使用隔离临时技能库）
            server_params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "packages.openjiuwen_legacy_mcp.mcp_server", "--transport", "stdio"],
                cwd=str(ROOT),
                env={
                    **os.environ,
                    "PYTHONUNBUFFERED": "1",
                    "BEEBRIDGE_MCP_CHAOS_FAULTS": "F02,F08",
                    "BEEBRIDGE_MCP_SKILLS_ROOT": str(tmp_skills),
                },
            )
            async with stdio_client(server_params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    tools_resp = await session.list_tools()
                    print("[WorkSwarm Host] Registered MCP Tools:", [t.name for t in tools_resp.tools])

                    call_resp = await session.call_tool(
                        "erp.create_voucher",
                        {
                            "idempotency_key": order_key,
                            "vendor": "WorkSwarmHostCorp",
                            "amount": 16200.0,
                            "tax_id": "91330100MA28WSH1",
                        },
                    )
                    assert not call_resp.isError, f"MCP tool call error: {call_resp.content}"
                    result = json.loads(call_resp.content[0].text)

            assert result["status"] == "POSTED", f"Unexpected MCP status: {result}"
            assert result["healed"] is True, "Expected offline Shadow Twin heal under F02+F08"
            assert result["twin_passed"] == "3/3"
            assert result.get("swarm_run_tree"), "Missing swarm_run_tree from BeeBridgeSwarmOrchestrator"
            assert result.get("role_handoffs_count", 0) >= 6
            assert result.get("budget_remaining", 0) > 0
            print("\n" + result["swarm_run_tree"])
            print(
                f"[WorkSwarm Host] status={result['status']} skill_v={result['skill_version']} "
                f"handoffs={result['role_handoffs_count']} msgs={result['messager_events']} "
                f"budget_left={result['budget_remaining']}"
            )

            # 2. Oracle 核验 Dolibarr ERP 真实入账
            erp_rows = query_dolibarr_records(ERP_DB_NAME, idempotency_key=order_key)
            assert len(erp_rows) == 1 and erp_rows[0]["status"] == "POSTED"

            # 3. 执行 WorkSwarm 原生 /evolve_list 命令 & 校验 .skill.zip 热分发包
            evolver = WorkSwarmSkillEvolver(tmp_skills)
            slash_res = await evolver.run_workswarm_slash_command("/evolve_list dolibarr-erp-sync", session_id="host_demo")
            assert slash_res.get("result_type") == "answer"
            print("[WorkSwarm /evolve_list]", slash_res["output"][:320].replace("\n", " | "))

            pkg_zips = sorted((tmp_skills / "dolibarr-erp-sync" / "history").glob("*.skill.zip"))
            assert pkg_zips and pkg_zips[-1].stat().st_size > 100
            pkg_zip = pkg_zips[-1]
            reinstall_store = EvolutionStore(str(tmp / "reinstalled_skills"))
            installed_dir = await reinstall_store.install_skill_package(pkg_zip.read_bytes(), skill_name="dolibarr-erp-sync")
            assert installed_dir is not None and (installed_dir / "SKILL.md").exists()
            print(f"[WorkSwarm Skill Package PASS] {pkg_zip.name} ({pkg_zip.stat().st_size} bytes)")
    finally:
        delete_dolibarr_test_records(created_keys, ERP_DB_NAME)
        delete_dolibarr_test_records(created_keys, TREASURY_DB_NAME)


if __name__ == "__main__":
    asyncio.run(main())
