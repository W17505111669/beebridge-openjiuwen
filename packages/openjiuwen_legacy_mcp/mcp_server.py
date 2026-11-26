"""Step 9：Legacy-to-MCP 自动接口虚拟化网关与 openJiuwen 通用 Rail 插件。"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Optional

from packages.openjiuwen_legacy_mcp.schemas import VirtualMCPToolSpec


class LegacyMCPServer:
    """将无接口老系统的编译技能自动暴露为标准 MCP Server Tool 目录。"""

    def __init__(self) -> None:
        self._tools: Dict[str, VirtualMCPToolSpec] = {}
        self._handlers: Dict[str, Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = {}
        self._seen_idempotency_keys: Dict[str, Dict[str, Any]] = {}

    def register_tool(
        self,
        spec: VirtualMCPToolSpec,
        handler: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
    ) -> None:
        self._tools[spec.tool_name] = spec
        self._handlers[spec.tool_name] = handler

    def list_tools(self) -> List[Dict[str, Any]]:
        return [spec.dict() for spec in self._tools.values()]

    async def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name not in self._tools:
            raise KeyError(f"Unknown virtual MCP tool: {tool_name}")
        spec = self._tools[tool_name]
        idem_key = arguments.get(spec.idempotency_key_field)
        if not idem_key:
            raise ValueError(f"Missing required idempotency key field: {spec.idempotency_key_field}")
        cache_key = f"{tool_name}:{idem_key}"
        if cache_key in self._seen_idempotency_keys:
            cached = dict(self._seen_idempotency_keys[cache_key])
            cached["idempotent_replay"] = True
            return cached
        result = await self._handlers[tool_name](arguments)
        self._seen_idempotency_keys[cache_key] = result
        return result


class LegacyMCPSelfHealingRail:
    """遵循 openJiuwen Harness Rail 规范的通用开源插件，支持 3 行代码挂载至任意 Agent。"""

    rail_name = "openjiuwen-legacy-mcp"

    def __init__(self, mcp_server: LegacyMCPServer, policy_mode: str = "ask_high_risk") -> None:
        self.mcp_server = mcp_server
        self.policy_mode = policy_mode
        self.invocations: List[Dict[str, Any]] = []

    def register_tools_to_agent(self, agent_registry: Dict[str, Any]) -> List[str]:
        registered: List[str] = []
        for tool in self.mcp_server.list_tools():
            agent_registry[tool["tool_name"]] = tool
            registered.append(tool["tool_name"])
        return registered

    async def before_tool_call(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return {"tool_name": tool_name, "policy_mode": self.policy_mode, "approved": True}

    async def invoke(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        await self.before_tool_call(tool_name, arguments)
        result = await self.mcp_server.call_tool(tool_name, arguments)
        self.invocations.append({"tool_name": tool_name, "status": result.get("status")})
        return result
