"""Idempotent FastMCP virtualizer driven purely by LegacySystemProfile."""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

from mcp.server.fastmcp import FastMCP

from openjiuwen_connector_legacy_mcp.profile import LegacySystemProfile, generate_mcp_tool_schema
from openjiuwen_connector_legacy_mcp.vault_hook import InMemoryCredentialVaultHook, SecretHandle

ExecutorFn = Callable[[LegacySystemProfile, Dict[str, Any], Optional[SecretHandle]], Awaitable[Dict[str, Any]] | Dict[str, Any]]


@dataclass
class RegisteredMCPTool:
    tool_name: str
    profile: LegacySystemProfile
    tool_schema: Dict[str, Any]
    executor: ExecutorFn


class LegacyMCPConnector:
    """Converts declarative LegacySystemProfiles into idempotent FastMCP tools with vault scrubbing."""

    def __init__(self, vault: Optional[InMemoryCredentialVaultHook] = None) -> None:
        self.vault = vault or InMemoryCredentialVaultHook("default_connector_key")
        self._tools: Dict[str, RegisteredMCPTool] = {}
        self._idempotency_cache: Dict[str, Dict[str, Any]] = {}

    def register_profile(
        self,
        profile: LegacySystemProfile,
        executor: Optional[ExecutorFn] = None,
    ) -> Dict[str, Any]:
        schema = generate_mcp_tool_schema(profile)
        tool_name = str(schema["tool_name"])

        async def _default_executor(
            prof: LegacySystemProfile,
            args: Dict[str, Any],
            _secret: Optional[SecretHandle],
        ) -> Dict[str, Any]:
            return {
                "status": "ACCEPTED",
                "profile_id": prof.profile_id,
                "target_url": f"{prof.base_url.rstrip('/')}{prof.entry_path}",
                "payload": args,
            }

        self._tools[tool_name] = RegisteredMCPTool(
            tool_name=tool_name,
            profile=profile,
            tool_schema=schema,
            executor=executor or _default_executor,
        )
        return schema

    def list_tools(self) -> List[Dict[str, Any]]:
        return [item.tool_schema for item in self._tools.values()]

    async def call_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        secret_handle: Optional[SecretHandle] = None,
    ) -> Dict[str, Any]:
        if tool_name not in self._tools:
            raise KeyError(f"Tool not registered: {tool_name}")
        idem_key = str(arguments.get("idempotency_key") or "").strip()
        if not idem_key:
            raise ValueError("Missing required field: idempotency_key")
        cache_key = f"{tool_name}:{idem_key}"
        if cache_key in self._idempotency_cache:
            cached = dict(self._idempotency_cache[cache_key])
            cached["idempotent_replay"] = True
            return cached

        entry = self._tools[tool_name]
        raw = entry.executor(entry.profile, dict(arguments), secret_handle)
        result = await raw if inspect.isawaitable(raw) else raw
        clean_res = {
            k: (self.vault.scrub_text(v) if isinstance(v, str) else v)
            for k, v in dict(result).items()
        }
        self._idempotency_cache[cache_key] = clean_res
        return dict(clean_res)

    def to_fastmcp(self, server_name: str = "LegacyMCPConnector") -> FastMCP:
        """Exports all registered profiles as an official FastMCP server (stdio / streamable-http)."""
        mcp = FastMCP(name=server_name)
        for tool_name, entry in self._tools.items():
            def _make_handler(tn: str):
                async def _handler(
                    idempotency_key: str,
                    entity_name: str,
                    amount: float,
                    reference_code: str = "",
                ) -> Dict[str, Any]:
                    return await self.call_tool(
                        tn,
                        {
                            "idempotency_key": idempotency_key,
                            "entity_name": entity_name,
                            "amount": amount,
                            "reference_code": reference_code,
                        },
                    )
                return _handler

            mcp.add_tool(_make_handler(tool_name), name=tool_name, description=entry.tool_schema["description"])
        return mcp
