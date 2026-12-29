import pytest
from packages.openjiuwen_legacy_mcp.profile_tools import web_directory, trigger_body

def test_directory():
    data = {"profiles":[{"profile_id":"qa-accept","custom_fields":[{"key":"product"}],
                          "amount_field_key":""}],
            "mcp_tools":[{"skill_id":"qa-accept","tool_name":"qa_accept.submit_entry",
                          "inputSchema":{"required":["product"],"properties":{"product":{"type":"string"}}}}]}
    tools = web_directory(data)
    t = tools["qa_accept.submit_entry"]
    assert "idempotency_key" in t["inputSchema"]["required"]
    assert trigger_body(t,{"idempotency_key":"T","product":"A"})["payload"] == {"product":"A"}
    with pytest.raises(ValueError):
        trigger_body(t,{"product":"A"})
    assert web_directory({"profiles":[],"mcp_tools":[]}) == {}


def test_match_console_business_fields_and_never_route_empty_ids_to_erp():
    profile = dict(profile_id="qa", display_name="QA", amount_field_key="",
                   custom_fields=[{"key": k} for k in ("vendor", "tax_id", "idempotency_key")])
    item = dict(skill_id="qa", tool_name="qa.submit_entry", inputSchema={
        "properties": {"vendor": {"type": "string"}, "tax_id": {"type": "string"}}})
    spec = web_directory({"profiles": [profile], "mcp_tools": [item]})[item["tool_name"]]
    body = trigger_body(spec, {"vendor": "商户", "tax_id": "V1", "idempotency_key": " T "})
    assert body["vendor"] == body["payload"]["vendor"] == "商户"
    assert body["tax_id"] == body["payload"]["tax_id"] == "V1"
    assert body["idempotency_key"] == body["payload"]["idempotency_key"] == "T"
    defaults = trigger_body(spec, {"idempotency_key": "T"})
    assert (defaults["vendor"], defaults["tax_id"]) == ("QA", "CUSTOM-APP")
    profile["profile_id"] = item["skill_id"] = ""
    item["tool_name"] = ".submit_entry"
    assert web_directory({"profiles": [profile], "mcp_tools": [item]}) == {}


def test_selected_amount_field_is_required_even_when_optional_in_dom():
    from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile
    from packages.twin_sandbox.profiles import generate_mcp_tool_schema

    form = TargetSystemProfile(
        profile_id="qa", display_name="QA", entry_path="/", list_path="/",
        custom_fields=[dict(key="budget", field_type="number"), dict(key="memo")],
        amount_field_key="budget",
    )
    schema = generate_mcp_tool_schema(form)
    assert set(schema["inputSchema"]["required"]) == {"idempotency_key", "budget"}
    spec = web_directory({"profiles": [form.model_dump()], "mcp_tools": [schema]})["qa.submit_entry"]
    with pytest.raises(ValueError):
        trigger_body(spec, {"idempotency_key": "T"})
    assert trigger_body(spec, {"idempotency_key": "T", "budget": 63000})["payload"] == {"budget": 63000}


@pytest.mark.asyncio
async def test_saved_handlers_refresh_and_reserve_normalized_names(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers import profiles as routes
    from packages.twin_sandbox import profiles
    from packages.openjiuwen_legacy_mcp.mcp_server import LegacyMCPServer
    from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile

    monkeypatch.setattr(profiles, "_CACHE", {})
    monkeypatch.setattr(api, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(api, "_RUNTIME_MCP_SERVER", LegacyMCPServer())
    calls = []

    async def run(req):
        calls.append(req)
        return {"status": "PENDING_APPROVAL" if len(calls) == 1 else "POSTED"}

    monkeypatch.setattr(routes.svc, "_run_trigger_via_engine", run)
    profile = dict(profile_id="qa-accept", display_name="Demo", base_url="http://localhost",
                   entry_path="/", list_path="/", amount_field_key="", custom_fields=[
                       dict(key="product", required=True),
                       dict(key="files", field_type="file", multiple=True),
                       dict(key="tags", field_type="select", multiple=True)])
    name = "qa_accept.submit_entry"
    api._RUNTIME_MCP_SERVER.register_profile_tool(TargetSystemProfile(**profile))
    assert api._RUNTIME_MCP_SERVER.list_tools() == []
    added = await routes.import_profile_api(api.ProfileImportRequest(profile=profile))
    assert added["mcp_tool_schema"]["publishable"]
    listing = await routes.list_profiles_api()
    tool, = listing["registered_server_tools"]
    assert tool["tool_name"] == name
    for field in ("files", "tags"):
        prop = tool["input_schema"]["properties"][field]
        assert prop["type"] == "array" and prop["items"]["type"] == "string"
    with pytest.raises(HTTPException) as conflict:
        await routes.import_profile_api(api.ProfileImportRequest(profile={**profile, "profile_id": "qa_accept"}))
    assert conflict.value.status_code == 409
    with pytest.raises(HTTPException) as bad_delete:
        await routes.delete_profile_api("qa_accept")
    assert bad_delete.value.status_code == 404
    args = {"product": "P", "idempotency_key": " T "}
    for bad in ({"approved_interrupt_id": "fake"}, {"files": "no"}, {"idempotency_key": " "}):
        with pytest.raises(ValueError):
            await api._RUNTIME_MCP_SERVER.call_tool(name, {**args, **bad})
    for status in ("PENDING_APPROVAL", "POSTED"):
        assert (await api._RUNTIME_MCP_SERVER.call_tool(name, args))["status"] == status
    assert len(calls) == 2 and calls[0].payload == {"product": "P"}
    assert calls[0].idempotency_key == "T" and calls[0].profile_id == "qa-accept"
    assert not calls[0].sync_treasury and not calls[0].approved_interrupt_id
    await routes.update_profile_api("qa-accept", {**profile, "amount_field_key": None})
    assert not (await routes.list_profiles_api())["registered_server_tools"]
    await routes.update_profile_api("qa-accept", profile)
    assert api._RUNTIME_MCP_SERVER.profile_names == {name}
    await routes.delete_profile_api("qa-accept")
    assert not (await routes.list_profiles_api())["registered_server_tools"]
    assert not (tmp_path / "profiles" / "qa_accept.json").exists()
