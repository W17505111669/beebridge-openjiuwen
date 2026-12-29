"""Step 9：Legacy-to-MCP 自动接口虚拟化网关（官方 mcp SDK FastMCP + openJiuwen Rail 插件）。"""
from __future__ import annotations

from packages.openjiuwen_legacy_mcp.version import RELEASE
import argparse
import json
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

_ORIG_STDOUT = sys.stdout
_STDIO_MODE = __name__ == "__main__" and ("--transport" not in sys.argv or "stdio" in sys.argv)
if _STDIO_MODE:
    # openjiuwen 导入期日志默认写 stdout，stdio 传输下必须重定向至 stderr 以保持 JSON-RPC 帧纯净
    sys.stdout = sys.stderr

import httpx
from mcp.server.fastmcp import FastMCP

from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp import intent, operation_store
from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    DesktopTaskRunner as DesktopTaskRunner,
    Win32DesktopBackend as Win32DesktopBackend,
    available_desktop_profiles,
)
from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.config import get_settings
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_ERP_URL,
    DOLIBARR_TREASURY_URL,
    ERP_DB_NAME,
    build_dolibarr_baseline_skill,
)
from packages.openjiuwen_legacy_mcp.profile_tools import ProfileFastMCP, web_directory
from packages.openjiuwen_legacy_mcp.workflow_engine import OrderSettlement, WorkflowHooks
from packages.openjiuwen_legacy_mcp.schemas import (
    CompiledSkillSpec,
    TargetSystemProfile,
    VirtualMCPToolSpec,
)
from packages.swarm_agents.swarmflow_entry import BeeBridgeSwarmOrchestrator
from packages.twin_sandbox.profiles import generate_mcp_tool_schema


class LegacyMCPServer:
    """将无接口老系统的编译技能注册为本地强幂等 MCP Tool 目录。"""

    def __init__(self) -> None:
        self._tools: Dict[str, VirtualMCPToolSpec] = {}
        self._handlers: Dict[str, Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = {}
        self._seen_idempotency_keys: Dict[str, Dict[str, Any]] = {}
        self.profile_names: set[str] = set()

    def register_tool(
        self,
        spec: VirtualMCPToolSpec,
        handler: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
    ) -> None:
        self._tools[spec.tool_name] = spec
        self._handlers[spec.tool_name] = handler

    def list_tools(self) -> List[Dict[str, Any]]:
        return [spec.model_dump() for spec in self._tools.values()]

    async def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name not in self._tools:
            raise KeyError(f"Unknown virtual MCP tool: {tool_name}")
        if tool_name in {"erp.create_voucher", "finance.reconcile_ledger", "erp.void_voucher"}:
            # The ERP handler checks the complete identity before any cache hit.
            return await self._handlers[tool_name](dict(arguments))
        if tool_name in self.profile_names:
            # The console owns persistent idempotency and approval transitions.
            return await self._handlers[tool_name](dict(arguments))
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

    def register_profile_tool(
        self,
        profile: TargetSystemProfile,
        handler: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        """只为已确认的自定义表单绑定真实处理器，其他配置仅返回接口定义。"""
        schema = generate_mcp_tool_schema(profile)
        tool_name = str(schema["tool_name"])
        if handler is None:
            return schema
        tools = web_directory({"profiles": [profile.model_dump()], "mcp_tools": [schema]})
        if tool_name not in tools:
            return schema
        if tool_name in self._tools:
            raise ValueError(f"工具名冲突：{tool_name}")
        schema = tools[tool_name]
        spec = VirtualMCPToolSpec(
            tool_name=tool_name,
            description=str(schema["description"]),
            skill_id=profile.profile_id,
            input_schema=dict(schema["inputSchema"]),
            saga_compensate_tool=str(schema.get("compensation_tool") or ""),
        )

        self.register_tool(spec, handler)
        self.profile_names.add(tool_name)
        return schema


class LegacyMCPSelfHealingRail:
    """兼容简化调用接口的自愈 Rail 门面（可绑定 BeeBridgeLegacyMCPRail 与 AuditLedger）。"""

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


class BeeBridgeMCPGateway:
    """面向真实 Dolibarr ERP/Treasury 的生产级虚拟化 MCP 业务网关（委托 BeeBridgeSwarmOrchestrator 六角色协同）。"""

    def __init__(
        self,
        *,
        runtime_dir: Optional[Path] = None,
        skills_root: Optional[Path] = None,
        erp_url: str = DOLIBARR_ERP_URL,
        treasury_url: str = DOLIBARR_TREASURY_URL,
        redis_url: Optional[str] = None,
        high_amount_threshold: Optional[float] = None,
        chaos_faults: Iterable[FaultId] = (),
        headless: bool = True,
    ) -> None:
        cfg = get_settings()
        self.orchestrator = BeeBridgeSwarmOrchestrator(
            runtime_dir=runtime_dir,
            skills_root=skills_root,
            erp_url=erp_url,
            treasury_url=treasury_url,
            redis_url=redis_url if redis_url is not None else cfg.redis_url,
            high_amount_threshold=high_amount_threshold,
            headless=headless,
        )
        self.engine = self.orchestrator.engine
        self.runtime_dir = self.engine.runtime_dir
        self.skills_root = self.engine.skills_root
        self.erp_url = self.engine.erp_url
        self.treasury_url = self.engine.treasury_url
        self.headless = self.engine.headless
        self.vault = self.engine.vault
        self.secret_handle = self.engine.secret_handle
        self.checkpointer = self.engine.checkpointer
        self.policy_engine = self.engine.policy_engine
        self.audit_ledger = self.engine.audit_ledger
        self.memory_store = self.engine.memory_store
        self.evolver = self.engine.evolver
        self.reconciler = self.engine.reconciler
        self.active_faults: List[FaultId] = list(chaos_faults)
        self.legacy_server = LegacyMCPServer()
        # One live continuation per successful create. Losing it can only disable a write.
        self._finance_grants: dict[str, tuple] = {}
        self._register_into_legacy_server()

    def _current_skill(self) -> CompiledSkillSpec:
        return self.engine.load_active_skill(self.erp_url)

    def _make_interceptor(self) -> Optional[PlaywrightChaosInterceptor]:
        if not self.active_faults:
            return None
        return PlaywrightChaosInterceptor(self.active_faults)

    def _register_into_legacy_server(self) -> None:
        self.legacy_server.register_tool(
            VirtualMCPToolSpec(
                tool_name="erp.create_voucher",
                description="Create enterprise counterparty & approved capital entry in Dolibarr ERP via 0-token compiled Playwright + self-healing Twin",
                skill_id="dolibarr-erp-sync",
                input_schema={
                    "type": "object",
                    "required": ["idempotency_key", "vendor", "amount", "tax_id"],
                },
                saga_compensate_tool="erp.void_voucher",
            ),
            lambda args: self.erp_create_voucher(
                idempotency_key=args.get("idempotency_key"),
                vendor=args.get("vendor"),
                amount=args.get("amount"),
                tax_id=args.get("tax_id"),
                approved_interrupt_id=str(args.get("approved_interrupt_id", "")),
                run_id=str(args.get("run_id", "")),
            ),
        )
        self.legacy_server.register_tool(
            VirtualMCPToolSpec(
                tool_name="erp.void_voucher",
                description="Read back an independently authorized compensation. A key alone never permits a void.",
                skill_id="dolibarr-erp-sync",
                input_schema={"type": "object", "required": ["idempotency_key"]},
            ),
            lambda args: self.erp_void_voucher(
                idempotency_key=str(args["idempotency_key"]),
                reason=str(args.get("reason", "saga_void")),
                target=str(args.get("target", "both")),
            ),
        )
        self.legacy_server.register_tool(
            VirtualMCPToolSpec(
                tool_name="finance.reconcile_ledger",
                description="Verify both ledgers and request an authorized treasury sync when needed",
                skill_id="dolibarr-erp-sync",
                input_schema={"type": "object", "required": ["idempotency_key", "vendor", "expected_amount", "tax_id"]},
                saga_compensate_tool="erp.void_voucher",
            ),
            lambda args: self.finance_reconcile_ledger(
                idempotency_key=args.get("idempotency_key"),
                vendor=args.get("vendor"),
                expected_amount=args.get("expected_amount"),
                tax_id=args.get("tax_id"),
                sync_treasury=args.get("sync_treasury", True) is True,
                rollback_on_fail=bool(args.get("rollback_on_fail", True)),
            ),
        )

    async def erp_create_voucher(
        self,
        idempotency_key: str,
        vendor: str,
        amount: float | str,
        tax_id: str,
        approved_interrupt_id: str = "",
        run_id: str = "",
    ) -> Dict[str, Any]:
        """Virtual MCP Tool: erp.create_voucher (delegates to BeeBridgeSwarmOrchestrator)."""
        order = self.engine.normalize_order(dict(
            idempotency_key=idempotency_key, vendor=vendor, amount=amount, tax_id=tax_id,
        ))
        if order is None:
            return {"status": "UNVERIFIED", "reason": "Incomplete or invalid order"}
        if self.erp_url != self.orchestrator.erp_url or self.erp_url != self.engine.erp_url:
            return {"status": "REVIEW_REQUIRED", "reason": "ERP target changed during gateway lifetime"}
        # A sealed ERP projection stays readable during an unrelated audit freeze.
        # This read-only branch cannot create a new finance grant.
        db = self.runtime_dir / "web_requests.db"
        if not approved_interrupt_id and db.is_file():
            key = intent.identity(ERP_DB_NAME, "dolibarr-erp-sync", "CREATE", order["idempotency_key"])
            row = operation_store.inspect_operation(db, key)
            if row and row["digest"] == intent.digest([order, self.engine.ledger_scope()]):
                if row["state"] == "VERIFIED" and row["evidence_ref"] and row["result"]:
                    return {**row["result"], "idempotent_replay": True}
        out = await self.orchestrator.execute_order(
            order,
            tool_name="erp.create_voucher",
            run_id=run_id or f"mcp_{uuid.uuid4().hex[:8]}",
            interceptor=self._make_interceptor(),
            approved_interrupt_id=approved_interrupt_id,
            sync_treasury=False,
            capture_screenshots=True,
        )
        out["swarm_run_tree"] = str(out.get("run_tree") or "")
        out["role_handoffs_count"] = len(out.get("role_handoffs") or [])
        if out.get("status") == "POSTED" and not out.get("idempotent_replay"):
            self._finance_grants[order["idempotency_key"]] = (
                dict(order), self.engine.ledger_scope(), str(out["erp_rows"][0]["rowid"]),
            )
        return out

    async def erp_void_voucher(
        self,
        idempotency_key: str,
        reason: str = "manual_void",
        target: str = "both",
    ) -> Dict[str, Any]:
        """Virtual MCP Tool: erp.void_voucher (delegates to BeeBridgeWorkflowEngine)."""
        return await self.engine.void_voucher(idempotency_key=idempotency_key, reason=reason, target=target)

    async def finance_reconcile_ledger(
        self,
        idempotency_key: str,
        vendor: str,
        expected_amount: float | str,
        tax_id: str,
        sync_treasury: bool = True,
        rollback_on_fail: bool = True,
    ) -> Dict[str, Any]:
        """Always verify both books. rollback_on_fail cannot grant compensation permission."""
        order = self.engine.normalize_order(dict(
            idempotency_key=idempotency_key, vendor=vendor, amount=expected_amount, tax_id=tax_id,
        ))
        if order is None:
            return {"status": "UNVERIFIED", "reason": "Incomplete or invalid order"}
        if (self.erp_url, self.treasury_url) != (self.engine.erp_url, self.engine.treasury_url):
            return {"status": "REVIEW_REQUIRED", "reason": "Ledger target changed"}
        key = order["idempotency_key"]
        scope = self.engine.ledger_scope()
        async with self.engine.idempotency_lock(key):
            grant = self._finance_grants.get(key)
            rowid = ""
            if grant and grant[:-1] == (order, scope):
                rowid = self._finance_grants.pop(key)[-1] if sync_treasury is True else ""
            flow = OrderSettlement(
                self.engine, f"recon_{uuid.uuid4().hex[:8]}", "finance.reconcile_ledger",
                order, self._current_skill(), self._make_interceptor(), sync_treasury is True,
                "ledger_readback", {}, None, WorkflowHooks(), existing=True, finance_grant=rowid, scope=scope,
            )
            async with flow.hooks.runtime.guard(sync_treasury):
                out = flow.hooks.runtime.finish(await flow.run())
            if out["treasury_rows"]:
                self._finance_grants.pop(key, None)
            return {**out, "checks": out["reconcile_checks"], "saga_triggered": False, "rollback_results": []}


def create_official_mcp_server(
    gateway: Optional[BeeBridgeMCPGateway] = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8120,
    console_url: str = "",
    client_factory: Callable[[], httpx.AsyncClient] | None = None,
) -> FastMCP:
    """构建官方 mcp SDK FastMCP Server（支持 stdio 与 streamable-http 双传输协议）。"""
    if console_url and client_factory is None:
        if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?/?", console_url, re.I):
            raise ValueError("本地网关只连接 http://127.0.0.1 或 http://localhost 控制台")
        console_port = httpx.URL(console_url).port
        if console_port is not None and not 1 <= console_port <= 65535:
            raise ValueError("控制台端口无效")

        def local_client() -> httpx.AsyncClient:
            return httpx.AsyncClient(base_url=console_url, timeout=90, trust_env=False)

        client_factory = local_client
    gw = gateway or BeeBridgeMCPGateway()
    mcp = ProfileFastMCP(
        client_factory=client_factory,
        name="BeeBridge-Legacy-MCP-Gateway",
        instructions=(
            "Zero-online-trial, self-healing MCP virtualization gateway for API-less Dolibarr ERP & Treasury systems. "
            "Exposes erp.create_voucher, erp.void_voucher, and finance.reconcile_ledger."
        ),
        host=host,
        port=port,
    )

    mcp.add_tool(
        gw.erp_create_voucher,
        name="erp.create_voucher",
        description="Create third-party & capital voucher entry in real Dolibarr ERP (0-token Tier1 + self-healing Twin + Redis approval).",
    )
    mcp.add_tool(
        gw.erp_void_voucher,
        name="erp.void_voucher",
        description="Read back an independently authorized compensation without repeating a void.",
    )
    mcp.add_tool(
        gw.finance_reconcile_ledger,
        name="finance.reconcile_ledger",
        description="Verify both ledgers and request an authorized treasury sync when needed.",
    )

    @mcp.tool(
        name="desktop.list_profiles",
        description="List declarative Windows desktop application profiles (e.g. SystemView / LegacySim 2004).",
    )
    def desktop_list_profiles() -> List[Dict[str, Any]]:
        return available_desktop_profiles()

    @mcp.tool(
        name="desktop.execute_task",
        description="Read-only compatibility endpoint. This tool cannot dispatch desktop writes.",
    )
    async def desktop_execute_task(
        profile_id: str,
        payload: Dict[str, Any],
        approved: bool = False,
    ) -> Dict[str, Any]:
        gw.audit_ledger.check_write()
        return {"status": "REVIEW_REQUIRED", "attempted": False,
                "reason": "No stable operation binding. Use desktop.auto_run with a persistent profile and document."}

    @mcp.tool(
        name="desktop.systemview_workflow",
        description="Read-only compatibility endpoint. SystemView workflow requires manual execution.",
    )
    async def desktop_systemview_workflow(
        sample_rate_hz: str = "100",
        amplitude_v: str = "1.5",
        frequency_hz: str = "12",
    ) -> Dict[str, Any]:
        gw.audit_ledger.check_write()
        return {"status": "REVIEW_REQUIRED", "attempted": False,
                "reason": "No stable operation binding. Use desktop.auto_run with a persistent profile and document."}

    @mcp.tool(
        name="desktop.auto_discover",
        description="Zero-touch discover a running Windows desktop app's neighbor-labeled controls and full Win32 menu tree.",
    )
    def desktop_auto_discover(
        title_regex: str,
        save_profile: bool = False,
    ) -> Dict[str, Any]:
        from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent

        agent = DesktopAutoAgent(
            skills_root=gw.skills_root,
            audit_ledger=gw.audit_ledger if isinstance(gw.audit_ledger, AuditLedger) else None,
        )
        prof, ctrl_count, disc_ms = agent.auto_discover(title_regex, save_profile=save_profile)
        return {
            "profile_id": prof.profile_id,
            "display_name": prof.display_name,
            "controls_discovered": ctrl_count,
            "menus_discovered": len(prof.menu_commands),
            "discovery_ms": disc_ms,
            "profile": prof.model_dump(),
        }

    @mcp.tool(
        name="desktop.auto_run",
        description="Zero-touch execute a natural-language goal and parameters on any running Windows desktop app.",
    )
    async def desktop_auto_run(
        title_regex: str,
        goal: str = "",
        params: Optional[Dict[str, Any]] = None,
        approved: bool = False,
        dry_run_dialog_cancel: bool = False,
        profile_id: str = "",
    ) -> Dict[str, Any]:
        from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent

        agent = DesktopAutoAgent(
            skills_root=gw.skills_root,
            audit_ledger=gw.audit_ledger if isinstance(gw.audit_ledger, AuditLedger) else None,
        )
        agent.checkpointer = gw.checkpointer
        res = await agent.auto_run(
            title_regex=title_regex,
            profile_id=profile_id,
            goal=goal,
            params=params or {},
            approved=approved,
            dry_run_dialog_cancel=dry_run_dialog_cancel,
        )
        return res.to_dict()

    @mcp.resource("beebridge://skills/dolibarr-erp-sync", mime_type="text/markdown")
    def read_dolibarr_skill() -> str:
        skill_md = gw.skills_root / "dolibarr-erp-sync" / "SKILL.md"
        if skill_md.exists():
            return skill_md.read_text(encoding="utf-8")
        return build_dolibarr_baseline_skill(gw.erp_url).model_dump_json(indent=2)

    @mcp.resource("beebridge://audit/status", mime_type="application/json")
    def read_audit_status() -> str:
        return json.dumps(
            {
                "audit_chain_valid": gw.audit_ledger.verify_audit_chain(),
                "writes_frozen": gw.audit_ledger.writes_frozen(),
                "bundle_count": len(gw.audit_ledger.list_bundles()),
                "quarantined_experiences": len(gw.memory_store.list_quarantined()),
            },
            ensure_ascii=False,
        )

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description=f"BeeBridge {RELEASE} Official MCP Virtualization Server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8120)
    parser.add_argument("--console-url", default="", help="Local web tool console, e.g. http://127.0.0.1:8100")
    args = parser.parse_args()

    print(f"[BeeBridge MCP] Starting FastMCP server (transport={args.transport})", file=sys.stderr, flush=True)
    raw_faults = (os.getenv("BEEBRIDGE_MCP_CHAOS_FAULTS") or "").strip()
    raw_skills = (os.getenv("BEEBRIDGE_MCP_SKILLS_ROOT") or "").strip()
    chaos_list = [FaultId(tok.strip()) for tok in raw_faults.split(",") if tok.strip()] if raw_faults else []
    skills_path = Path(raw_skills) if raw_skills else None
    gw = BeeBridgeMCPGateway(chaos_faults=chaos_list, skills_root=skills_path) if (chaos_list or skills_path) else None
    server = create_official_mcp_server(gateway=gw, host=args.host, port=args.port, console_url=args.console_url)
    sys.stdout = _ORIG_STDOUT
    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
