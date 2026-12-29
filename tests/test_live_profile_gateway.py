import json
import httpx
import pytest
from packages.openjiuwen_legacy_mcp.profile_tools import ProfileFastMCP

@pytest.mark.asyncio
async def test_discover_and_submit():
    calls = []
    def route(req):
        if req.url.path == "/api/profiles":
            return httpx.Response(200,json={"profiles":[dict(profile_id="qa",custom_fields=[{"key":"product"}],amount_field_key="")],
                "mcp_tools":[dict(skill_id="qa",tool_name="qa.submit_entry",description="test",
                  inputSchema=dict(type="object",required=["product"],properties={"product":{"type":"string"}}))]})
        assert req.url.path == "/api/mcp/trigger"
        calls.append(json.loads(req.content))
        return httpx.Response(200,json={"status":"UNVERIFIED"})
    def factory():
        return httpx.AsyncClient(base_url="http://localhost",transport=httpx.MockTransport(route))
    app = ProfileFastMCP("qa",client_factory=factory)
    assert "qa.submit_entry" in {x.name for x in await app.list_tools()}
    res = await app.call_tool("qa.submit_entry",{"product":"P","idempotency_key":"T"})
    assert json.loads(res[0].text)["status"] == "UNVERIFIED"
    assert len(calls) == 1 and calls[0]["profile_id"] == "qa"
