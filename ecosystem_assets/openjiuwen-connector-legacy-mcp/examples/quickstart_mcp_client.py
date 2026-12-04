"""Quickstart example: load generic legacy system profiles, register MCP tools, verify idempotency & vault scrubbing."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from openjiuwen_connector_legacy_mcp import InMemoryCredentialVaultHook, LegacyMCPConnector, load_profile


async def main() -> None:
    asset_dir = Path(__file__).resolve().parents[1]
    vault = InMemoryCredentialVaultHook("example_master_key_2026")
    pwd_handle = vault.put_secret("crm_portal_pwd", "TopSecretExample#99")

    connector = LegacyMCPConnector(vault=vault)
    for prof_file in sorted((asset_dir / "profiles").glob("*.json")):
        prof = load_profile(prof_file)
        schema = connector.register_profile(prof)
        print(f"Registered MCP Tool: {schema['tool_name']} -> {schema['target_url']}")

    first = await connector.call_tool(
        "generic_crm_ticket.submit_entry",
        {"idempotency_key": "CRM-2026-001", "entity_name": "Northstar Logistics", "amount": 4200.0, "reference_code": "CTR-88"},
        secret_handle=pwd_handle,
    )
    replay = await connector.call_tool(
        "generic_crm_ticket.submit_entry",
        {"idempotency_key": "CRM-2026-001", "entity_name": "Northstar Logistics", "amount": 4200.0, "reference_code": "CTR-88"},
    )
    assert first["status"] == "ACCEPTED"
    assert replay.get("idempotent_replay") is True

    fastmcp_srv = connector.to_fastmcp()
    print("FastMCP Server ready:", fastmcp_srv.name)
    print(json.dumps({"first": first, "replay": replay}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
