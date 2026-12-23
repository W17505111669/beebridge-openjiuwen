"""Step 9：Legacy-to-MCP 自动接口虚拟化网关（官方 mcp SDK FastMCP + openJiuwen Rail 插件）。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

_ORIG_STDOUT = sys.stdout
_STDIO_MODE = __name__ == "__main__" and ("--transport" not in sys.argv or "stdio" in sys.argv)
if _STDIO_MODE:
    # openjiuwen 导入期日志默认写 stdout，stdio 传输下必须重定向至 stderr 以保持 JSON-RPC 帧纯净
    sys.stdout = sys.stderr

from mcp.server.fastmcp import FastMCP

from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    DesktopTaskRunner,
    Win32DesktopBackend,
    available_desktop_profiles,
)
from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.config import get_settings
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_ERP_URL,
    DOLIBARR_TREASURY_URL,
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    build_dolibarr_baseline_skill,
    extract_card_url_from_receipt,
    query_dolibarr_records,
    query_dolibarr_records_via_ui,
    void_dolibarr_record,
    void_dolibarr_record_via_ui,
)
from packages.openjiuwen_legacy_mcp.errors import ReconciliationFailedError
from packages.openjiuwen_legacy_mcp.reconciler import SagaCompensator
from packages.openjiuwen_legacy_mcp.schemas import (
    AuditBundle,
    CompiledSkillSpec,
    TargetSystemProfile,
    VirtualMCPToolSpec,
)
from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager, Tier1CompiledExecutor
from packages.swarm_agents.swarmflow_entry import BeeBridgeSwarmOrchestrator
from packages.twin_sandbox.profiles import generate_mcp_tool_schema


class LegacyMCPServer:
    """将无接口老系统的编译技能注册为本地强幂等 MCP Tool 目录。"""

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
        return [spec.model_dump() for spec in self._tools.values()]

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

    def register_profile_tool(
        self,
        profile: TargetSystemProfile,
        handler: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        """将任意 TargetSystemProfile 热注册为强幂等 FastMCP Virtual Tool 并返回 Schema。"""
        schema = generate_mcp_tool_schema(profile)
        tool_name = str(schema["tool_name"])
        spec = VirtualMCPToolSpec(
            tool_name=tool_name,
            description=str(schema["description"]),
            skill_id=profile.profile_id,
            input_schema=dict(schema["inputSchema"]),
            saga_compensate_tool=str(schema.get("compensation_tool") or ""),
        )

        async def _default_profile_handler(args: Dict[str, Any]) -> Dict[str, Any]:
            return {"status": "REGISTERED_PROFILE_READY", "tool_name": tool_name, "arguments": args}

        self.register_tool(spec, handler or _default_profile_handler)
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
        high_amount_threshold: float = 50000.0,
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
                idempotency_key=str(args["idempotency_key"]),
                vendor=str(args["vendor"]),
                amount=float(args["amount"]),
                tax_id=str(args["tax_id"]),
                approved_interrupt_id=str(args.get("approved_interrupt_id", "")),
                run_id=str(args.get("run_id", "")),
            ),
        )
        self.legacy_server.register_tool(
            VirtualMCPToolSpec(
                tool_name="erp.void_voucher",
                description="Saga compensating action: void (status=0) counterparty entry in Dolibarr ERP & Treasury MariaDB",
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
                description="Three-way reconciliation across MCP payload, Dolibarr ERP, and Dolibarr Treasury with automatic Saga rollback",
                skill_id="dolibarr-erp-sync",
                input_schema={"type": "object", "required": ["idempotency_key", "vendor", "expected_amount", "tax_id"]},
                saga_compensate_tool="erp.void_voucher",
            ),
            lambda args: self.finance_reconcile_ledger(
                idempotency_key=str(args["idempotency_key"]),
                vendor=str(args["vendor"]),
                expected_amount=float(args["expected_amount"]),
                tax_id=str(args["tax_id"]),
                sync_treasury=bool(args.get("sync_treasury", True)),
                rollback_on_fail=bool(args.get("rollback_on_fail", True)),
            ),
        )

    async def erp_create_voucher(
        self,
        idempotency_key: str,
        vendor: str,
        amount: float,
        tax_id: str,
        approved_interrupt_id: str = "",
        run_id: str = "",
    ) -> Dict[str, Any]:
        """Virtual MCP Tool: erp.create_voucher (delegates to BeeBridgeSwarmOrchestrator)."""
        cache_key = f"erp.create_voucher:{idempotency_key}"
        if cache_key in self.legacy_server._seen_idempotency_keys:
            cached = dict(self.legacy_server._seen_idempotency_keys[cache_key])
            cached["idempotent_replay"] = True
            return cached

        out = await self.orchestrator.execute_order(
            {
                "idempotency_key": idempotency_key,
                "vendor": vendor,
                "amount": float(amount),
                "tax_id": tax_id,
            },
            tool_name="erp.create_voucher",
            run_id=run_id or f"mcp_{uuid.uuid4().hex[:8]}",
            interceptor=self._make_interceptor(),
            approved_interrupt_id=approved_interrupt_id,
            sync_treasury=False,
            capture_screenshots=True,
        )
        out["swarm_run_tree"] = str(out.get("run_tree") or "")
        out["role_handoffs_count"] = len(out.get("role_handoffs") or [])
        if out.get("status") == "POSTED":
            self.legacy_server._seen_idempotency_keys[cache_key] = out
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
        expected_amount: float,
        tax_id: str,
        sync_treasury: bool = True,
        rollback_on_fail: bool = True,
    ) -> Dict[str, Any]:
        """Virtual MCP Tool: finance.reconcile_ledger (UI-only Playwright reconciliation + SagaCompensator)."""
        run_id = f"recon_{uuid.uuid4().hex[:6]}"
        use_oracle = self.engine.db_oracle_mode
        fin_card_url = ""
        saga = SagaCompensator()
        if use_oracle:
            saga.record_step(
                "erp.void_voucher",
                lambda: void_dolibarr_record(ERP_DB_NAME, idempotency_key, reason="Saga rollback on reconcile/downstream fail"),
            )
            treasury_rows = query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=idempotency_key)
        else:
            saga.record_async_step(
                "erp.void_voucher",
                lambda: void_dolibarr_record_via_ui(
                    self.erp_url,
                    idempotency_key,
                    vault=self.vault,
                    secret_handle=self.secret_handle,
                    reason="Saga UI rollback on reconcile/downstream fail",
                    headless=self.headless,
                ),
            )
            treasury_rows = await query_dolibarr_records_via_ui(
                self.treasury_url,
                idempotency_key,
                vault=self.vault,
                secret_handle=self.secret_handle,
                headless=self.headless,
            )

        downstream_error = ""
        if sync_treasury and not treasury_rows:
            fin_skill = build_dolibarr_baseline_skill(self.treasury_url)
            executor = Tier1CompiledExecutor(vault=self.vault, capture_screenshots=False)
            interceptor = self._make_interceptor()
            try:
                async with BrowserSessionManager(
                    headless=self.headless,
                    interceptor=interceptor,
                    dolibarr_login={"base_url": self.treasury_url, "vault": self.vault, "secret_handle": self.secret_handle},
                ) as fin_page:
                    fin_res = await executor.execute(
                        f"{run_id}_fin",
                        fin_skill,
                        fin_page,
                        {
                            "idempotency_key": idempotency_key,
                            "vendor": vendor,
                            "amount": float(expected_amount),
                            "tax_id": tax_id,
                        },
                        secret_handle=self.secret_handle,
                    )
                    fin_card_url = extract_card_url_from_receipt(str(fin_res.get("receipt_text", "")))
            except Exception as exc:
                downstream_error = str(exc)

        if downstream_error:
            rb = await saga.arollback_all(downstream_error) if rollback_on_fail else []
            return {
                "status": "ROLLED_BACK",
                "saga_triggered": True,
                "idempotency_key": idempotency_key,
                "reason": downstream_error,
                "rollback_results": rb,
            }

        if use_oracle:
            erp_rows = query_dolibarr_records(ERP_DB_NAME, idempotency_key=idempotency_key)
            treasury_rows = query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=idempotency_key)
        else:
            erp_rows = await query_dolibarr_records_via_ui(
                self.erp_url,
                idempotency_key,
                vault=self.vault,
                secret_handle=self.secret_handle,
                headless=self.headless,
            )
            treasury_rows = await query_dolibarr_records_via_ui(
                self.treasury_url,
                idempotency_key,
                vault=self.vault,
                secret_handle=self.secret_handle,
                headless=self.headless,
                card_url=fin_card_url,
            )

        try:
            rate, checks = self.reconciler.reconcile(
                expected={"idempotency_key": idempotency_key, "amount": float(expected_amount), "tax_id": tax_id},
                erp_rows=erp_rows,
                finance_rows=treasury_rows,
            )
        except ReconciliationFailedError as exc:
            rb = await saga.arollback_all(str(exc)) if rollback_on_fail else []
            if rollback_on_fail:
                if use_oracle:
                    void_dolibarr_record(TREASURY_DB_NAME, idempotency_key, reason=str(exc))
                else:
                    await void_dolibarr_record_via_ui(
                        self.treasury_url,
                        idempotency_key,
                        vault=self.vault,
                        secret_handle=self.secret_handle,
                        reason=str(exc),
                        headless=self.headless,
                        card_url=fin_card_url,
                    )
            bundle = self.audit_ledger.append(
                AuditBundle(
                    run_id=run_id,
                    idempotency_key=idempotency_key,
                    tool_name="finance.reconcile_ledger",
                    tier_used="Tier0_Protocol",
                    twin_verified=False,
                    reconciliation_rate=float(exc.details.get("rate", 0.0)),
                    approver_signature="saga_compensator_triggered",
                )
            )
            return {
                "status": "ROLLED_BACK",
                "saga_triggered": True,
                "idempotency_key": idempotency_key,
                "reason": str(exc),
                "details": exc.details,
                "rollback_results": rb,
                "audit_sha256": bundle.bundle_sha256,
            }

        bundle = self.audit_ledger.append(
            AuditBundle(
                run_id=run_id,
                idempotency_key=idempotency_key,
                tool_name="finance.reconcile_ledger",
                tier_used="Tier0_Protocol",
                twin_verified=True,
                reconciliation_rate=rate,
                approver_signature="reconciled_100pct",
            )
        )
        return {
            "status": "RECONCILED",
            "idempotency_key": idempotency_key,
            "reconciliation_rate": rate,
            "checks": checks,
            "audit_sha256": bundle.bundle_sha256,
        }


def create_official_mcp_server(
    gateway: Optional[BeeBridgeMCPGateway] = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8120,
) -> FastMCP:
    """构建官方 mcp SDK FastMCP Server（支持 stdio 与 streamable-http 双传输协议）。"""
    gw = gateway or BeeBridgeMCPGateway()
    mcp = FastMCP(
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
        description="Saga compensating action: void (status=0) entry in Dolibarr ERP/Treasury MariaDB.",
    )
    mcp.add_tool(
        gw.finance_reconcile_ledger,
        name="finance.reconcile_ledger",
        description="Reconcile Dolibarr ERP vs Dolibarr Treasury MariaDB ledgers and auto-trigger Saga rollback on mismatch or 500.",
    )

    @mcp.tool(
        name="desktop.list_profiles",
        description="List declarative Windows desktop application profiles (e.g. SystemView / LegacySim 2004).",
    )
    def desktop_list_profiles() -> List[Dict[str, Any]]:
        return available_desktop_profiles()

    @mcp.tool(
        name="desktop.execute_task",
        description="Execute a legacy Windows desktop GUI task via Tier-1 Win32/UIA, Snapshot Shadow Twin SoM healing, and HITL guardrails.",
    )
    async def desktop_execute_task(
        profile_id: str,
        payload: Dict[str, Any],
        approved: bool = False,
    ) -> Dict[str, Any]:
        runner = DesktopTaskRunner(
            Win32DesktopBackend(),
            skills_root=gw.skills_root,
            audit_ledger=gw.audit_ledger if isinstance(gw.audit_ledger, AuditLedger) else None,
        )
        res = await runner.execute_task(profile_id, payload, approved=approved)
        return {
            "run_id": res.run_id,
            "status": res.status,
            "tier_used": res.tier_used,
            "token_used": res.token_used,
            "latency_ms": res.latency_ms,
            "outbound_twin_actions": res.outbound_twin_actions,
            "prod_trial_errors": res.prod_trial_errors,
            "verified_cases": res.verified_cases,
            "audit_sha256": res.audit_sha256,
            "message": res.message,
        }

    @mcp.tool(
        name="desktop.systemview_workflow",
        description="Run 6-stage real SystemView 5.0 DSP simulation workflow safely against an isolated .svu copy.",
    )
    async def desktop_systemview_workflow(
        sample_rate_hz: str = "100",
        amplitude_v: str = "1.5",
        frequency_hz: str = "12",
    ) -> Dict[str, Any]:
        import asyncio
        import tempfile

        from packages.openjiuwen_legacy_mcp.systemview_controller import SystemViewController

        ctrl = SystemViewController(
            skills_root=gw.skills_root,
            audit_ledger=gw.audit_ledger if isinstance(gw.audit_ledger, AuditLedger) else None,
        )
        with tempfile.TemporaryDirectory(prefix="beebridge_sv_mcp_", ignore_cleanup_errors=True) as tmp_dir:
            tmp_path = Path(tmp_dir)
            result = await asyncio.to_thread(
                ctrl.run_full_qam_workflow,
                work_dir=tmp_path,
                comparison_out=tmp_path / "systemview_e2e_comparison.png",
                sample_rate_hz=sample_rate_hz,
                amplitude_v=amplitude_v,
                frequency_hz=frequency_hz,
            )
            return result.to_dict()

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
    ) -> Dict[str, Any]:
        from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent

        agent = DesktopAutoAgent(
            skills_root=gw.skills_root,
            audit_ledger=gw.audit_ledger if isinstance(gw.audit_ledger, AuditLedger) else None,
        )
        res = await agent.auto_run(
            title_regex=title_regex,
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
                "bundle_count": len(gw.audit_ledger.list_bundles()),
                "quarantined_experiences": len(gw.memory_store.list_quarantined()),
            },
            ensure_ascii=False,
        )

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description="BeeBridge 4.0 Official MCP Virtualization Server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8120)
    args = parser.parse_args()

    print(f"[BeeBridge MCP] Starting FastMCP server (transport={args.transport})", file=sys.stderr, flush=True)
    sys.stdout = _ORIG_STDOUT
    raw_faults = (os.getenv("BEEBRIDGE_MCP_CHAOS_FAULTS") or "").strip()
    raw_skills = (os.getenv("BEEBRIDGE_MCP_SKILLS_ROOT") or "").strip()
    chaos_list = [FaultId(tok.strip()) for tok in raw_faults.split(",") if tok.strip()] if raw_faults else []
    skills_path = Path(raw_skills) if raw_skills else None
    gw = BeeBridgeMCPGateway(chaos_faults=chaos_list, skills_root=skills_path) if (chaos_list or skills_path) else None
    server = create_official_mcp_server(gateway=gw, host=args.host, port=args.port)
    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
