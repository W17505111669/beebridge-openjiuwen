"""Shared contract for saved web forms and the console execution endpoint."""
from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy

import httpx
from jsonschema import Draft202012Validator
from mcp.server.fastmcp import FastMCP
from mcp.types import TextContent, Tool

from packages.twin_sandbox.profiles import BUILTIN_WEB_PROFILE_IDS


def web_directory(data: dict) -> dict[str, dict]:
    """Return callable forms only, without mutating the console's definitions."""
    rows = {p["profile_id"]: p for p in data["profiles"]}
    tools = {}
    for item in data["mcp_tools"]:
        profile_id = item["skill_id"]
        profile = rows.get(profile_id)
        if (not profile or not profile_id.strip() or item.get("publishable") is False
                or profile_id in BUILTIN_WEB_PROFILE_IDS or profile.get("is_builtin_demo")
                or not profile.get("custom_fields") or profile.get("amount_field_key") is None):
            continue
        name = profile_id.replace("-", "_") + ".submit_entry"
        if name in tools:
            raise ValueError(f"工具名冲突：{name}")
        if item["tool_name"] != name:
            raise ValueError(f"工具名与表单不匹配：{name}")
        spec = deepcopy(item)
        spec["display_name"] = profile.get("display_name") or profile_id
        spec["uses_order_field"] = any(f["key"] == "idempotency_key" for f in profile["custom_fields"])
        schema = spec["inputSchema"]
        schema["properties"]["idempotency_key"] = {
            "type": "string", "minLength": 1, "description": "Business ID for deduplication",
        }
        required = set(schema.get("required", [])) | {"idempotency_key"}
        amount_key = profile["amount_field_key"]
        if amount_key:
            if amount_key not in schema["properties"]:
                continue
            required.add(amount_key)
        schema["required"] = sorted(required)
        schema["additionalProperties"] = False
        tools[name] = spec
    return tools


def trigger_body(spec: dict, args: dict) -> dict:
    """Only declared fields go in payload. Routing and approval are server controlled."""
    if not isinstance(args, dict) or not Draft202012Validator(spec["inputSchema"]).is_valid(args):
        raise ValueError("工具参数与当前定义不一致，请重新获取工具列表并检查必填项")
    fields = dict(args)
    key = fields.pop("idempotency_key").strip()
    if not key:
        raise ValueError("请填写任务单号")
    # Match the console's business identity, including forms with an explicit order field.
    if spec.get("uses_order_field"):
        fields["idempotency_key"] = key
    return {
        "profile_id": spec["skill_id"], "tool_name": spec["tool_name"],
        "vendor": fields.get("vendor", spec.get("display_name") or spec["skill_id"]),
        "tax_id": fields.get("tax_id", "CUSTOM-APP"),
        "idempotency_key": key, "payload": fields, "sync_treasury": False,
    }


class ProfileFastMCP(FastMCP):
    """Discover saved web forms on demand. Fixed tools remain local to FastMCP."""

    def __init__(self, *args, client_factory: Callable[[], httpx.AsyncClient] | None = None, **kwargs):
        self.client_factory = client_factory
        super().__init__(*args, **kwargs)

    async def directory(self) -> dict[str, dict]:
        if self.client_factory is None:
            return {}
        async with self.client_factory() as client:
            response = await client.get("/api/profiles")
            response.raise_for_status()
            return web_directory(response.json())

    async def list_tools(self) -> list[Tool]:
        fixed = await super().list_tools()
        dynamic = await self.directory()
        if dynamic.keys() & {tool.name for tool in fixed}:
            raise ValueError("表单工具名与内置工具冲突")
        return fixed + [
            Tool(name=name, description=spec.get("description"), inputSchema=spec["inputSchema"])
            for name, spec in dynamic.items()
        ]

    async def call_tool(self, name: str, arguments: dict):
        if self.client_factory is None or not name.endswith(".submit_entry"):
            return await super().call_tool(name, arguments)
        # Recheck the current form even when the client cached an earlier tools/list.
        spec = (await self.directory()).get(name)
        if spec is None:
            raise ValueError("表单未发布或已移除")
        body = trigger_body(spec, arguments)
        async with self.client_factory() as client:
            response = await client.post("/api/mcp/trigger", json=body)
            response.raise_for_status()
            return [TextContent(type="text", text=json.dumps(response.json(), ensure_ascii=False))]
