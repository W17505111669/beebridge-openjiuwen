from __future__ import annotations

from pathlib import Path
import pytest

from openjiuwen_connector_legacy_mcp import (
    InMemoryCredentialVaultHook,
    LegacyMCPConnector,
    load_profile,
)

PROFILES_DIR = Path(__file__).resolve().parents[1] / "profiles"


@pytest.mark.asyncio
async def test_connector_registers_generic_profiles_and_enforces_idempotency() -> None:
    vault = InMemoryCredentialVaultHook("unit_test_secret_key")
    handle = vault.put_secret("portal_pwd", "SensitivePwd!777")
    assert "SensitivePwd!777" not in handle.placeholder

    calls = 0

    async def fake_exec(prof, args, _sec):
        nonlocal calls
        calls += 1
        return {
            "status": "POSTED",
            "profile_id": prof.profile_id,
            "echo_debug": "debug password SensitivePwd!777 should be scrubbed",
            "idempotency_key": args["idempotency_key"],
        }

    conn = LegacyMCPConnector(vault=vault)
    crm = load_profile(PROFILES_DIR / "generic_crm_ticket.json")
    hr = load_profile(PROFILES_DIR / "generic_hr_onboarding.json")

    s1 = conn.register_profile(crm, executor=fake_exec)
    s2 = conn.register_profile(hr, executor=fake_exec)
    assert s1["tool_name"] == "generic_crm_ticket.submit_entry"
    assert s2["tool_name"] == "generic_hr_onboarding.submit_entry"
    assert len(conn.list_tools()) == 2

    res1 = await conn.call_tool(
        s1["tool_name"],
        {"idempotency_key": "K-100", "entity_name": "Acme", "amount": 500.0},
        secret_handle=handle,
    )
    assert res1["status"] == "POSTED"
    assert "SensitivePwd!777" not in res1["echo_debug"]
    assert "***REDACTED***" in res1["echo_debug"]

    res2 = await conn.call_tool(
        s1["tool_name"],
        {"idempotency_key": "K-100", "entity_name": "Acme", "amount": 500.0},
    )
    assert res2.get("idempotent_replay") is True
    assert calls == 1

    srv = conn.to_fastmcp("TestConnector")
    assert srv.name == "TestConnector"
