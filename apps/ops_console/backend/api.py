"""蜂桥 4.0 控制面 FastAPI + WebSocket 网关（委托 BeeBridgeWorkflowEngine，全异步无阻塞 + CORS）。"""
from __future__ import annotations

import asyncio
from collections import deque
import hmac
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Deque, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import httpx
from playwright.async_api import Error as PlaywrightError
import pymysql
from pydantic import BaseModel
import redis.exceptions

from apps.chaos_proxy.fault_catalog import FaultId
from apps.chaos_proxy.playwright_interceptor import PlaywrightChaosInterceptor
from apps.chaos_proxy.server import (
    FaultToggleRequest,
    enable_weekend_upgrade,
    get_active_interceptor,
    get_chaos_status,
    reset_chaos,
    set_faults,
)
from apps.ops_console.backend.event_bus import ConsoleEventBus
from apps.legacy_expense_portal.server import query_expense_records
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.config import get_settings
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    build_dolibarr_baseline_skill,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.errors import BeeBridgeError
from packages.openjiuwen_legacy_mcp.mcp_server import LegacyMCPServer
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer, PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle, CompiledSkillSpec, ExecutionTraceEvent, TargetSystemProfile
from packages.openjiuwen_legacy_mcp.storage_utils import locked_read_text
from packages.openjiuwen_legacy_mcp.tier1_compiled import get_active_browser_count, get_peak_browser_count
from packages.openjiuwen_legacy_mcp.ui_profile_adapter import (
    build_profile_baseline_skill,
    execute_profile_order_with_twin,
    void_profile_record_via_ui,
)
from packages.openjiuwen_legacy_mcp.workflow_engine import (
    BeeBridgeWorkflowEngine,
    WorkflowHooks,
    active_idempotency_locks_count,
)
from packages.swarm_agents.swarmflow_entry import BeeBridgeSwarmOrchestrator, load_swarm_topology
from packages.twin_sandbox.profiles import (
    generate_mcp_tool_schema,
    list_target_profiles,
    load_target_profile,
    register_target_profile,
)

_CFG = get_settings()
REPO_ROOT = _CFG.repo_root
RUNTIME_DIR = Path(__file__).resolve().parent / ".runtime"
SKILLS_ROOT = REPO_ROOT / "packages" / "swarm_agents" / "skills"
FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"
FRONTEND_HTML = FRONTEND_DIR / "index.html"

CHECKPOINTER = PersistentInterruptCheckpointer(RUNTIME_DIR / "interrupts.json", redis_url=_CFG.redis_url)
LEDGER = AuditLedger(RUNTIME_DIR / "audit_ledger.json")
MEMORY_STORE = ExternalMemoryStore(store_path=RUNTIME_DIR / "external_memory.json")
EVENT_BUS = ConsoleEventBus(max_history=250)

_ALLOWED_CORS_ORIGINS = [
    o for o in (_CFG.ops_console_cors_origins or []) if o and o != "*"
] or ["http://127.0.0.1:8100", "http://localhost:8100"]

app = FastAPI(title="BeeBridge 4.0 Ops Console API", version="4.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-API-Key"],
)
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _get_console_api_key() -> str:
    return (os.getenv("OPS_CONSOLE_API_KEY") or _CFG.ops_console_api_key or "").strip()


def _is_public_demo_mode() -> bool:
    raw = os.getenv("PUBLIC_DEMO_MODE")
    if raw is not None:
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return bool(_CFG.public_demo_mode)


def _get_demo_rate_limit_per_min() -> int:
    raw = os.getenv("DEMO_RATE_LIMIT_PER_MIN")
    if raw is not None and raw.strip():
        try:
            return max(1, int(raw.strip()))
        except ValueError:
            pass
    return max(1, int(_CFG.demo_rate_limit_per_min))


class SlidingWindowRateLimiter:
    """轻量级内存滑动窗口 IP 限流器（仅在 PUBLIC_DEMO_MODE=true 时激活）。"""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self.window_seconds = window_seconds
        self._hits: Dict[str, Deque[float]] = {}

    def reset(self) -> None:
        self._hits.clear()

    def check(self, client_ip: str, limit: int, now: Optional[float] = None) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_seconds
        q = self._hits.setdefault(client_ip, deque())
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= limit:
            retry_after = max(1, int(self.window_seconds - (ts - q[0])) + 1)
            return False, retry_after
        q.append(ts)
        if len(self._hits) > 2048:
            stale = [ip for ip, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
            for ip in stale:
                self._hits.pop(ip, None)
        return True, 0


DEMO_RATE_LIMITER = SlidingWindowRateLimiter(window_seconds=60.0)
_INTERRUPT_FAULTS: Dict[str, List[FaultId]] = {}
_INTERRUPT_PROFILES: Dict[str, str] = {}
_RUNTIME_MCP_SERVER = LegacyMCPServer()
for _init_prof in list_target_profiles(RUNTIME_DIR / "profiles"):
    _RUNTIME_MCP_SERVER.register_profile_tool(_init_prof)
_RATE_LIMITED_POST_PREFIXES = (
    "/api/scenarios/",
    "/api/mcp/trigger",
    "/api/approvals/",
    "/api/chaos/",
)


@app.middleware("http")
async def public_demo_rate_limit_middleware(request: Request, call_next: Any) -> Any:
    if _is_public_demo_mode() and request.method.upper() == "POST":
        path = request.url.path
        if any(path.startswith(p) for p in _RATE_LIMITED_POST_PREFIXES):
            fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
            client_ip = fwd or (request.client.host if request.client else "unknown")
            limit = _get_demo_rate_limit_per_min()
            allowed, retry_after = DEMO_RATE_LIMITER.check(client_ip, limit)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={
                        "error_code": "RATE_LIMIT_EXCEEDED",
                        "message": f"Public demo rate limit exceeded ({limit} requests/min per IP). Retry in {retry_after}s.",
                        "retry_after_seconds": retry_after,
                    },
                    headers={"Retry-After": str(retry_after)},
                )
    return await call_next(request)


async def require_console_auth(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> str:
    expected = _get_console_api_key()
    if not expected:
        raise HTTPException(
            status_code=500,
            detail={"error_code": "AUTH_MISCONFIGURED", "message": "OPS_CONSOLE_API_KEY is not configured"},
        )
    token = (x_api_key or "").strip()
    if not token and authorization:
        scheme, _, cred = authorization.strip().partition(" ")
        if scheme.lower() == "bearer":
            token = cred.strip()
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(
            status_code=401,
            detail={"error_code": "UNAUTHORIZED", "message": "Missing or invalid X-API-Key / Bearer token"},
        )
    return token


async def require_demo_or_console_auth(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> str:
    """PUBLIC_DEMO_MODE=false 时严格要求 X-API-Key；开启公网体验模式时放行受控只读/演练接口。"""
    if _is_public_demo_mode():
        return "public_demo"
    return await require_console_auth(x_api_key=x_api_key, authorization=authorization)


class ResumeRequest(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    approver_id: str = "ops_duty_lead"
    comment: str = ""
    auto_execute: bool = True


class MCPTriggerRequest(BaseModel):
    tool_name: str = "erp.create_voucher"
    profile_id: str = "dolibarr-erp-sync"
    idempotency_key: str = ""
    vendor: str = "阿里云华东节点"
    amount: float = 15800.0
    tax_id: str = "91330100MA2800001X"
    sync_treasury: bool = True
    approved_interrupt_id: str = ""
    faults: Optional[List[FaultId]] = None


class ProfileImportRequest(BaseModel):
    profile: Optional[Dict[str, Any]] = None
    template_id: Optional[str] = None
    raw_json: Optional[str] = None


class ChaosSetRequest(BaseModel):
    faults: List[FaultId] = []


def _build_workflow_engine() -> BeeBridgeWorkflowEngine:
    return BeeBridgeWorkflowEngine(
        runtime_dir=RUNTIME_DIR,
        skills_root=SKILLS_ROOT,
        checkpointer=CHECKPOINTER,
        audit_ledger=LEDGER,
        memory_store=MEMORY_STORE,
    )


def _build_swarm_orchestrator() -> BeeBridgeSwarmOrchestrator:
    return BeeBridgeSwarmOrchestrator(
        runtime_dir=RUNTIME_DIR,
        skills_root=SKILLS_ROOT,
        checkpointer=CHECKPOINTER,
        audit_ledger=LEDGER,
        memory_store=MEMORY_STORE,
    )


def _safe_query_rows_sync(db_name: str, limit: int = 25) -> Dict[str, Any]:
    try:
        rows = query_dolibarr_records(db_name, limit=limit)
        return {"available": True, "rows": rows, "error_code": "", "error": ""}
    except (pymysql.MySQLError, OSError, RuntimeError, TimeoutError) as exc:
        return {"available": False, "rows": [], "error_code": "DB_UNAVAILABLE", "error": str(exc)}


def _safe_query_expense_sync(limit: int = 25) -> Dict[str, Any]:
    try:
        raw = query_expense_records()[:limit]
        mapped = [
            {
                "id": r["id"],
                "idempotency_key": r["ticket_no"],
                "vendor": r["vendor_name"],
                "amount": float(r["expense_amount"]),
                "tax_id": r["cost_center"],
                "status": r["status"],
                "created_at": r["created_at"],
            }
            for r in raw
        ]
        return {"available": True, "rows": mapped, "error": ""}
    except Exception as exc:
        return {"available": False, "rows": [], "error": str(exc)}


def _resolve_profile_sync(profile_id: str) -> TargetSystemProfile:
    all_profs = {p.profile_id: p for p in list_target_profiles(RUNTIME_DIR / "profiles")}
    if profile_id in all_profs:
        return all_profs[profile_id]
    return load_target_profile(profile_id)


def _load_active_skill_sync(profile_id: str = "dolibarr-erp-sync") -> CompiledSkillSpec:
    compiled_file = SKILLS_ROOT / profile_id / "compiled_skill.json"
    if compiled_file.exists():
        return CompiledSkillSpec.model_validate_json(locked_read_text(compiled_file))
    if profile_id == "dolibarr-erp-sync":
        return build_dolibarr_baseline_skill(_CFG.dolibarr_erp_url)
    prof = _resolve_profile_sync(profile_id)
    base_url = _CFG.legacy_expense_portal_url if profile_id == "legacy-expense-portal" else prof.base_url
    return build_profile_baseline_skill(prof, base_url=base_url)


def _load_disk_bench_results_sync() -> Dict[str, Any]:
    sota_path = REPO_ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_external_sota.json"
    external_sota: Dict[str, Any] = {}
    if sota_path.exists():
        try:
            external_sota = json.loads(locked_read_text(sota_path, "{}"))
        except (OSError, json.JSONDecodeError, ValueError):
            external_sota = {}
    candidates = [
        REPO_ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_results.json",
        REPO_ROOT / "docs" / "bench" / "chaosbench_results.json",
        RUNTIME_DIR / "chaosbench_results.json",
    ]
    for path in candidates:
        if path.exists():
            try:
                data = json.loads(locked_read_text(path, "{}"))
                return {"available": True, "source": str(path), "external_sota": external_sota, **data}
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                return {
                    "available": False,
                    "source": str(path),
                    "error_code": "BENCH_PARSE_ERROR",
                    "error": str(exc),
                    "external_sota": external_sota,
                    "summary": {},
                    "rows": [],
                }
    return {"available": False, "source": "", "external_sota": external_sota, "summary": {}, "rows": []}


def _make_ws_hooks() -> WorkflowHooks:
    def _on_trace(ev: ExecutionTraceEvent) -> None:
        action_label = str(ev.evidence.get("intent") or ev.evidence.get("action") or f"step_{ev.step_index}")
        EVENT_BUS.publish_nowait(
            "trace_step",
            {
                "run_id": ev.run_id,
                "step_id": ev.step_index,
                "action": action_label,
                "status": ev.status,
                "tier": ev.tier.value,
                "latency_ms": ev.latency_ms,
                "token_used": ev.token_used,
                "evidence": json.dumps(ev.evidence, ensure_ascii=False) if ev.evidence else "",
                "screenshot_b64": ev.screenshot_b64 or "",
                "role": ev.role or "runner",
                "role_status": "RUNNING",
            },
        )

    async def _publish(ev_type: str, data: Dict[str, Any]) -> None:
        await EVENT_BUS.publish(ev_type, data)

    return WorkflowHooks(publish_event=_publish, on_trace=_on_trace)


async def _execute_heterogeneous_profile(req: MCPTriggerRequest) -> Dict[str, Any]:
    profile_id = req.profile_id or "legacy-expense-portal"
    prof = await asyncio.to_thread(_resolve_profile_sync, profile_id)
    base_url = (
        (os.getenv("LEGACY_EXPENSE_PORTAL_URL") or _CFG.legacy_expense_portal_url).rstrip("/")
        if profile_id == "legacy-expense-portal"
        else prof.base_url.rstrip("/")
    )
    if not base_url:
        raise HTTPException(status_code=422, detail={"error_code": "PROFILE_NO_BASE_URL", "message": f"Profile {profile_id} has no base_url configured"})

    try:
        async with httpx.AsyncClient(timeout=3.0) as cli:
            hc = await cli.get(f"{base_url}/health")
            if hc.status_code >= 500:
                raise RuntimeError(f"HTTP {hc.status_code}")
    except Exception as exc:
        raise HTTPException(status_code=503, detail={"error_code": "TARGET_UNAVAILABLE", "message": f"{profile_id} at {base_url} unavailable: {exc}"}) from exc

    eff_run = f"swarm_{uuid.uuid4().hex[:8]}"
    eff_key = (req.idempotency_key or f"EXP-{uuid.uuid4().hex[:6].upper()}").strip()
    tool_name = req.tool_name if req.tool_name != "erp.create_voucher" else f"{profile_id.replace('-', '_')}.submit_entry"
    faults = list(req.faults or [])
    EVENT_BUS.active_profile_id = profile_id

    await EVENT_BUS.publish(
        "run_started",
        {"run_id": eff_run, "profile_id": profile_id, "tool_name": tool_name, "idempotency_key": eff_key, "vendor": req.vendor, "amount": float(req.amount), "tax_id": req.tax_id, "role": "leader", "role_status": "RUNNING"},
    )
    await EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "leader", "to_role": "guardian", "event": "policy_check_request", "role": "guardian", "role_status": "RUNNING"})

    pol = PolicyEngine(high_amount_threshold=_CFG.high_amount_threshold)
    approver_sig = "auto_policy_allow"
    if pol.evaluate(tool_name, amount=float(req.amount)) == "ask":
        approved = False
        if req.approved_interrupt_id:
            try:
                rec = await CHECKPOINTER.aget(req.approved_interrupt_id)
                if rec.status == "APPROVED":
                    approved = True
                    approver_sig = rec.approver_signature or f"approved:{req.approved_interrupt_id}"
            except KeyError:
                pass
        if not approved:
            rec = await CHECKPOINTER.asuspend(
                run_id=eff_run,
                idempotency_key=eff_key,
                tool_name=tool_name,
                reason=f"[{profile_id}] High-amount control: amount={req.amount:.2f} >= {_CFG.high_amount_threshold:.2f}",
                risk_level="high",
                step_index=6,
                payload={"idempotency_key": eff_key, "vendor": req.vendor, "amount": float(req.amount), "tax_id": req.tax_id, "profile_id": profile_id},
            )
            _INTERRUPT_FAULTS[rec.interrupt_id] = list(faults)
            _INTERRUPT_PROFILES[rec.interrupt_id] = profile_id
            pending_out = {
                "status": "PENDING_APPROVAL",
                "profile_id": profile_id,
                "run_id": eff_run,
                "interrupt_id": rec.interrupt_id,
                "idempotency_key": eff_key,
                "vendor": req.vendor,
                "amount": float(req.amount),
                "tax_id": req.tax_id,
                "reason": rec.reason,
                "role": "guardian",
                "role_status": "SUSPENDED",
            }
            await EVENT_BUS.publish("interrupt_pending", pending_out)
            return pending_out

    await EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "guardian", "to_role": "runner", "event": "execute_tier1_request", "role": "runner", "role_status": "RUNNING"})
    vault = CredentialVault(master_key=_CFG.credential_vault_key)
    pwd_handle = vault.put_secret(f"{profile_id}_pwd", _CFG.expense_portal_password)
    active_skill = await asyncio.to_thread(_load_active_skill_sync, profile_id)
    hooks = _make_ws_hooks()
    res = await execute_profile_order_with_twin(
        prof,
        {"idempotency_key": eff_key, "vendor": req.vendor, "amount": float(req.amount), "tax_id": req.tax_id},
        vault=vault,
        secret_handle=pwd_handle,
        skills_root=SKILLS_ROOT,
        skill=active_skill,
        base_url=base_url,
        chaos_faults=faults,
        headless=_CFG.playwright_headless,
        capture_screenshots=True,
        include_screenshot_b64=True,
        on_trace=hooks.on_trace,
    )
    if res["healed"] and res.get("heal_meta"):
        hm = res["heal_meta"]
        await EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "runner", "to_role": "scout", "event": "capture_twin_snapshot_request", "role": "scout", "role_status": "RUNNING"})
        await EVENT_BUS.publish(
            "twin_snapshot_ready",
            {"run_id": eff_run, "profile_id": profile_id, "snapshot_id": hm.get("snapshot_id", ""), "som_marks_count": hm.get("som_marks_count", 0), "som_screenshot_b64": hm.get("som_screenshot_b64", ""), "role": "scout", "role_status": "COMPLETED"},
        )
        await EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "scout", "to_role": "weaver", "event": "heal_in_twin_request", "role": "weaver", "role_status": "RUNNING"})
        await EVENT_BUS.publish(
            "twin_healed",
            {
                "run_id": eff_run,
                "profile_id": profile_id,
                "new_version": res["skill_version"],
                "evolved_from": res.get("evolved_from", ""),
                "twin_passed": res["twin_passed"],
                "prompt_tokens": res["prompt_tokens"],
                "completion_tokens": res["completion_tokens"],
                "model_name": res["model_name"],
                "diff_lines": res["diff_lines"],
                "som_screenshot_b64": res.get("som_screenshot_b64", ""),
                "outbound_prod_calls": res["outbound_prod_calls"],
                "verification_report": res.get("verification_report", {}),
                "role": "weaver",
                "role_status": "HEALED",
            },
        )
        await EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "weaver", "to_role": "runner", "event": "replay_healed_skill_request", "role": "runner", "role_status": "RUNNING"})

    await EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "runner", "to_role": "auditor", "event": "reconcile_and_audit_request", "role": "auditor", "role_status": "RUNNING"})

    if FaultId.F12 in faults:
        void_res = await void_profile_record_via_ui(prof, base_url, eff_key, vault, pwd_handle, detail_url=res.get("detail_url", ""), headless=_CFG.playwright_headless)
        bundle = LEDGER.append(
            AuditBundle(run_id=eff_run, idempotency_key=eff_key, tool_name=tool_name, tier_used="Tier2_Twin_Multimodal" if res["healed"] else "Tier1_Compiled", twin_verified=True, reconciliation_rate=0.0, approver_signature=f"saga_rolled_back:{approver_sig}")
        )
        MEMORY_STORE.record_outcome(signature=f"{profile_id}:submit", skill_id=profile_id, fault_type="RECON_FAIL", success=False)
        out = {
            "status": "ROLLED_BACK",
            "profile_id": profile_id,
            "run_id": eff_run,
            "idempotency_key": eff_key,
            "reason": f"[{profile_id}] F12 cross-ledger mismatch detected -> Saga UI VOIDED",
            "rollback_steps": [void_res],
            "audit_sha256": bundle.bundle_sha256,
            "screenshot_b64": res.get("prod_screenshot_b64", ""),
            "role": "auditor",
            "role_status": "ROLLED_BACK",
        }
        await EVENT_BUS.publish("saga_rolled_back", out)
        return out

    bundle = LEDGER.append(
        AuditBundle(run_id=eff_run, idempotency_key=eff_key, tool_name=tool_name, tier_used="Tier2_Twin_Multimodal" if res["healed"] else "Tier1_Compiled", twin_verified=True, reconciliation_rate=res["reconciliation_rate"], dom_diff=res.get("diff_lines", []), approver_signature=approver_sig)
    )
    MEMORY_STORE.record_outcome(signature=f"{profile_id}:submit", skill_id=profile_id, fault_type="DRIFT_HEALED" if res["healed"] else "NONE", success=True)
    final_out = {
        "status": "POSTED",
        "profile_id": profile_id,
        "run_id": eff_run,
        "idempotency_key": eff_key,
        "vendor": req.vendor,
        "amount": float(req.amount),
        "tax_id": req.tax_id,
        "healed": res["healed"],
        "skill_version": res["skill_version"],
        "evolved_from": res.get("evolved_from", ""),
        "twin_passed": res["twin_passed"],
        "outbound_prod_calls": res["outbound_prod_calls"],
        "verification_report": res.get("verification_report", {}),
        "token_used": res["token_used"],
        "prompt_tokens": res["prompt_tokens"],
        "completion_tokens": res["completion_tokens"],
        "model_name": res["model_name"],
        "latency_ms": res["latency_ms"],
        "reconciliation_rate": res["reconciliation_rate"],
        "reconcile_checks": res["reconcile_checks"],
        "audit_sha256": bundle.bundle_sha256,
        "diff_lines": res.get("diff_lines", []),
        "screenshot_b64": res.get("prod_screenshot_b64", ""),
        "som_screenshot_b64": res.get("som_screenshot_b64", ""),
        "role": "auditor",
        "role_status": "COMPLETED",
    }
    await EVENT_BUS.publish("run_completed", final_out)
    return final_out


async def _run_trigger_via_engine(req: MCPTriggerRequest) -> Dict[str, Any]:
    EVENT_BUS.bind_loop()
    EVENT_BUS.active_profile_id = req.profile_id or "dolibarr-erp-sync"
    if req.profile_id and req.profile_id != "dolibarr-erp-sync":
        return await _execute_heterogeneous_profile(req)
    orch = _build_swarm_orchestrator()
    interceptor = PlaywrightChaosInterceptor(req.faults) if req.faults is not None else get_active_interceptor()
    try:
        out = await orch.execute_order(
            {
                "idempotency_key": req.idempotency_key,
                "vendor": req.vendor,
                "amount": req.amount,
                "tax_id": req.tax_id,
            },
            tool_name=req.tool_name,
            interceptor=interceptor,
            approved_interrupt_id=req.approved_interrupt_id,
            sync_treasury=req.sync_treasury,
            capture_screenshots=True,
            include_screenshot_b64=True,
            hooks=_make_ws_hooks(),
        )
        if req.faults is not None and out.get("status") == "PENDING_APPROVAL" and out.get("interrupt_id"):
            _INTERRUPT_FAULTS[str(out["interrupt_id"])] = list(req.faults)
            _INTERRUPT_PROFILES[str(out["interrupt_id"])] = "dolibarr-erp-sync"
        return out
    except BeeBridgeError as exc:
        await EVENT_BUS.publish(
            "run_failed",
            {"error_code": exc.code.value, "error": str(exc), "role": "leader", "role_status": "FAILED"},
        )
        raise HTTPException(
            status_code=422,
            detail={"error_code": exc.code.value, "message": str(exc), "details": exc.details},
        ) from exc
    except (httpx.HTTPError, pymysql.MySQLError, redis.exceptions.RedisError, OSError, TimeoutError) as exc:
        await EVENT_BUS.publish(
            "run_failed",
            {"error_code": "INFRA_UNAVAILABLE", "error": str(exc), "role": "leader", "role_status": "FAILED"},
        )
        raise HTTPException(
            status_code=503,
            detail={"error_code": "INFRA_UNAVAILABLE", "message": str(exc)},
        ) from exc
    except (PlaywrightError, RuntimeError, ValueError, KeyError) as exc:
        await EVENT_BUS.publish(
            "run_failed",
            {"error_code": "WORKFLOW_EXECUTION_ERROR", "error": str(exc), "role": "leader", "role_status": "FAILED"},
        )
        raise HTTPException(
            status_code=500,
            detail={"error_code": "WORKFLOW_EXECUTION_ERROR", "message": str(exc)},
        ) from exc


@app.get("/", response_class=HTMLResponse)
async def get_console_ui() -> str:
    return await asyncio.to_thread(FRONTEND_HTML.read_text, "utf-8")


@app.get("/api/health")
async def health_check() -> Dict[str, Any]:
    pub = _is_public_demo_mode()
    return {
        "status": "ok",
        "auth_required": bool(_get_console_api_key()) and not pub,
        "public_demo_mode": pub,
        "demo_rate_limit_per_min": _get_demo_rate_limit_per_min(),
    }


@app.post("/api/metrics/reset", dependencies=[Depends(require_console_auth)])
async def reset_console_metrics() -> Dict[str, Any]:
    EVENT_BUS.reset_metrics()
    return {"status": "reset"}


@app.post("/api/demo/reset", dependencies=[Depends(require_console_auth)])
async def reset_demo_environment() -> Dict[str, Any]:
    """一键清理非基线压测脏单据、重置混沌开关并清空面板实时遥测缓存。"""
    from scripts.cleanup_dirty_records import cleanup_dirty_records, cleanup_expense_portal_records

    cleanup_summary = await asyncio.to_thread(cleanup_dirty_records)
    expense_summary = await asyncio.to_thread(cleanup_expense_portal_records)
    for prof_dir_name in ("dolibarr-erp-sync", "legacy-expense-portal"):
        compiled = SKILLS_ROOT / prof_dir_name / "compiled_skill.json"
        if compiled.exists():
            try:
                compiled.unlink()
            except OSError:
                pass
    chaos_res = reset_chaos()
    EVENT_BUS.reset_metrics()
    EVENT_BUS.latest_prod_screenshot_b64 = ""
    EVENT_BUS.latest_twin_som_screenshot_b64 = ""
    await EVENT_BUS.publish("chaos_updated", {"active_faults": [], "preset": "demo_reset"})
    await EVENT_BUS.publish("demo_reset", {"cleanup": cleanup_summary, "expense_cleanup": expense_summary})
    return {
        "status": "reset",
        "cleanup": cleanup_summary,
        "expense_cleanup": expense_summary,
        "chaos": chaos_res,
    }


@app.get("/api/profiles", dependencies=[Depends(require_demo_or_console_auth)])
async def list_profiles_api() -> Dict[str, Any]:
    profiles = await asyncio.to_thread(list_target_profiles, RUNTIME_DIR / "profiles")
    schemas = [generate_mcp_tool_schema(p) for p in profiles]
    templates = {
        p.profile_id: p.model_dump()
        for p in profiles
        if p.profile_id in {"internal-expense-ticket", "legacy-expense-portal"}
    }
    return {
        "active_profile_id": EVENT_BUS.active_profile_id,
        "profiles": [p.model_dump() for p in profiles],
        "mcp_tools": schemas,
        "templates": templates,
        "registered_server_tools": _RUNTIME_MCP_SERVER.list_tools(),
    }


@app.post("/api/profiles/import", dependencies=[Depends(require_console_auth)])
async def import_profile_api(req: ProfileImportRequest) -> Dict[str, Any]:
    """校验并热注册新的老系统 JSON Profile 到 FastMCP 工具目录。"""
    try:
        if req.raw_json:
            prof_dict = json.loads(req.raw_json)
        elif req.profile:
            prof_dict = dict(req.profile)
        elif req.template_id:
            prof_dict = _resolve_profile_sync(req.template_id).model_dump()
        else:
            raise HTTPException(status_code=422, detail={"error_code": "EMPTY_PROFILE", "message": "Provide profile, raw_json, or template_id"})
        prof = TargetSystemProfile.model_validate(prof_dict)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail={"error_code": "INVALID_PROFILE", "message": str(exc)}) from exc

    saved = await asyncio.to_thread(register_target_profile, prof, persist_dir=RUNTIME_DIR / "profiles")
    schema = _RUNTIME_MCP_SERVER.register_profile_tool(saved)
    await EVENT_BUS.publish("profile_imported", {"profile_id": saved.profile_id, "display_name": saved.display_name, "mcp_tool_schema": schema})
    return {
        "status": "REGISTERED",
        "profile": saved.model_dump(),
        "mcp_tool_schema": schema,
        "total_tools": len(_RUNTIME_MCP_SERVER.list_tools()),
    }


@app.get("/api/overview", dependencies=[Depends(require_demo_or_console_auth)])
async def get_overview(profile_id: str = "") -> Dict[str, Any]:
    eff_profile = profile_id.strip() or EVENT_BUS.active_profile_id or "dolibarr-erp-sync"
    topo = await asyncio.to_thread(load_swarm_topology)
    chaos = get_chaos_status()
    pending = await CHECKPOINTER.alist_pending()
    bundles = await asyncio.to_thread(LEDGER.list_bundles)
    audit_ok = await asyncio.to_thread(LEDGER.verify_audit_chain)
    profiles = await asyncio.to_thread(list_target_profiles, RUNTIME_DIR / "profiles")
    erp_live, treasury_live, exp_live = await asyncio.gather(
        asyncio.to_thread(_safe_query_rows_sync, ERP_DB_NAME, 50),
        asyncio.to_thread(_safe_query_rows_sync, TREASURY_DB_NAME, 50),
        asyncio.to_thread(_safe_query_expense_sync, 50),
    )
    return {
        "team_name": topo["team_name"],
        "swarm_roles": topo["roles"],
        "active_profile_id": eff_profile,
        "profiles_count": len(profiles),
        "active_faults": chaos["active_faults"],
        "pending_approvals": [r.model_dump() for r in pending],
        "audit_chain_valid": audit_ok,
        "audit_bundles_count": len(bundles),
        "live_erp_count": len(erp_live["rows"]),
        "live_treasury_count": len(treasury_live["rows"]),
        "mariadb_available": erp_live["available"] and treasury_live["available"],
        "expense_portal_count": len(exp_live["rows"]),
        "expense_portal_available": exp_live["available"],
        "active_roles": dict(EVENT_BUS.active_roles),
        "max_concurrent_browsers": _CFG.max_concurrent_browsers,
        "peak_browsers_live": get_peak_browser_count("live"),
        "peak_browsers_twin": get_peak_browser_count("twin"),
        "cumulative_prompt_tokens": EVENT_BUS.cumulative_prompt_tokens,
        "cumulative_completion_tokens": EVENT_BUS.cumulative_completion_tokens,
        "last_run_summary": dict(EVENT_BUS.last_run_summary),
        "last_twin_verification": dict(EVENT_BUS.last_twin_verification),
        "last_swarm_meta": dict(EVENT_BUS.last_swarm_meta),
        "latest_prod_screenshot_b64": EVENT_BUS.latest_prod_screenshot_b64,
        "latest_twin_som_screenshot_b64": EVENT_BUS.latest_twin_som_screenshot_b64,
    }


@app.get("/api/ledger/live", dependencies=[Depends(require_demo_or_console_auth)])
async def get_live_ledger(limit: int = 30, profile_id: str = "dolibarr-erp-sync") -> Dict[str, Any]:
    if profile_id == "legacy-expense-portal":
        exp = await asyncio.to_thread(_safe_query_expense_sync, limit)
        return {
            "profile_id": profile_id,
            "available": exp["available"],
            "rows": exp["rows"],
            "erp_rows": exp["rows"],
            "treasury_rows": [],
            "error": exp["error"],
        }
    erp, treasury = await asyncio.gather(
        asyncio.to_thread(_safe_query_rows_sync, ERP_DB_NAME, limit),
        asyncio.to_thread(_safe_query_rows_sync, TREASURY_DB_NAME, limit),
    )
    return {
        "profile_id": profile_id,
        "available": erp["available"] and treasury["available"],
        "erp_rows": erp["rows"],
        "treasury_rows": treasury["rows"],
        "error": erp["error"] or treasury["error"],
    }


@app.get("/api/skills/current", dependencies=[Depends(require_demo_or_console_auth)])
async def get_current_skill(profile_id: str = "dolibarr-erp-sync") -> Dict[str, Any]:
    skill = await asyncio.to_thread(_load_active_skill_sync, profile_id)
    skill_md_path = SKILLS_ROOT / profile_id / "SKILL.md"
    skill_md = await asyncio.to_thread(locked_read_text, skill_md_path, "")
    return {
        "profile_id": profile_id,
        "skill": skill.model_dump(),
        "skill_md": skill_md,
        "memory_active_count": len(MEMORY_STORE.list_active()),
        "memory_quarantined_count": len(MEMORY_STORE.list_quarantined()),
    }


@app.get("/api/approvals", dependencies=[Depends(require_demo_or_console_auth)])
async def list_approvals() -> Dict[str, Any]:
    items = await CHECKPOINTER.alist_pending()
    return {"items": [r.model_dump() for r in items]}


@app.get("/api/auth/verify", dependencies=[Depends(require_console_auth)])
async def verify_console_auth() -> Dict[str, Any]:
    return {"authenticated": True}


@app.post("/api/approvals/{interrupt_id}/resume", dependencies=[Depends(require_demo_or_console_auth)])
async def resume_approval(interrupt_id: str, req: ResumeRequest) -> Dict[str, Any]:
    EVENT_BUS.bind_loop()
    try:
        rec = await CHECKPOINTER.aresume_from_interrupt(interrupt_id, req.decision, req.approver_id, req.comment)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown interrupt_id: {interrupt_id}") from exc

    exec_result: Optional[Dict[str, Any]] = None
    void_result: Optional[Dict[str, Any]] = None
    payload = dict(rec.payload or {})
    if req.auto_execute and payload.get("idempotency_key") and payload.get("vendor"):
        if rec.status == "APPROVED":
            saved_faults = _INTERRUPT_FAULTS.pop(interrupt_id, None)
            saved_profile = _INTERRUPT_PROFILES.pop(interrupt_id, str(payload.get("profile_id") or "dolibarr-erp-sync"))
            trig = MCPTriggerRequest(
                tool_name=rec.tool_name or "erp.create_voucher",
                profile_id=saved_profile,
                idempotency_key=str(payload["idempotency_key"]),
                vendor=str(payload["vendor"]),
                amount=float(payload.get("amount", 0.0)),
                tax_id=str(payload.get("tax_id", "91330100MA2800001X")),
                approved_interrupt_id=interrupt_id,
                faults=saved_faults,
            )
            exec_result = await _run_trigger_via_engine(trig)
        else:
            void_res: Dict[str, Any] = {}
            audit_sha = ""
            try:
                engine = _build_workflow_engine()
                void_out = await engine.void_voucher(
                    rec.idempotency_key,
                    reason=f"HITL rejected: {req.comment}",
                    target="both",
                )
                void_res = dict(void_out.get("results") or {})
                audit_sha = str(void_out.get("audit_sha256") or "")
            except (PlaywrightError, pymysql.MySQLError, OSError, RuntimeError, TimeoutError) as exc:
                void_res["error_code"] = "VOID_WARNING"
                void_res["warning"] = str(exc)
            if not audit_sha:
                bundle = LEDGER.append(
                    AuditBundle(
                        run_id=rec.run_id,
                        idempotency_key=rec.idempotency_key,
                        tool_name=rec.tool_name,
                        tier_used="Tier0_Protocol",
                        twin_verified=True,
                        reconciliation_rate=1.0,
                        approver_signature=rec.approver_signature or f"rejected:{req.approver_id}",
                    )
                )
                audit_sha = bundle.bundle_sha256
            void_result = {"status": "REJECTED_VOIDED", "void": void_res, "audit_sha256": audit_sha}

    await EVENT_BUS.publish(
        "interrupt_resumed",
        {
            "interrupt_id": rec.interrupt_id,
            "idempotency_key": rec.idempotency_key,
            "status": rec.status,
            "approver_id": req.approver_id,
            "approver_signature": rec.approver_signature,
            "execution_result": exec_result,
            "void_result": void_result,
            "role": "guardian",
            "role_status": "COMPLETED" if rec.status == "APPROVED" else "REJECTED",
        },
    )
    return {"item": rec.model_dump(), "execution_result": exec_result, "void_result": void_result}


@app.post("/api/mcp/trigger", dependencies=[Depends(require_demo_or_console_auth)])
async def trigger_mcp(req: MCPTriggerRequest) -> Dict[str, Any]:
    return await _run_trigger_via_engine(req)


@app.post("/api/scenarios/{scenario_id}", dependencies=[Depends(require_demo_or_console_auth)])
async def trigger_preset_scenario(
    scenario_id: Literal["A", "B", "C"],
    profile_id: str = "dolibarr-erp-sync",
) -> Dict[str, Any]:
    """一键演练剧本入口：A=F02+F08断网孪生自愈，B=高额挂起HITL，C=F12跨库篡改Saga冲销（支持双异构靶场）。"""
    prefix = "EXP" if profile_id != "dolibarr-erp-sync" else "SCN"
    key = f"{prefix}-{scenario_id}-{uuid.uuid4().hex[:6].upper()}"
    if scenario_id == "A":
        set_faults(FaultToggleRequest(faults=[FaultId.F02, FaultId.F08]))
        await EVENT_BUS.publish("chaos_updated", {"active_faults": ["F02", "F08"], "preset": "scenario_A"})
        return await _run_trigger_via_engine(
            MCPTriggerRequest(
                profile_id=profile_id,
                idempotency_key=key,
                vendor="剧本A-孪生自愈采购",
                amount=15800.0,
                faults=[FaultId.F02, FaultId.F08],
            )
        )
    if scenario_id == "B":
        reset_chaos()
        await EVENT_BUS.publish("chaos_updated", {"active_faults": [], "preset": "scenario_B"})
        return await _run_trigger_via_engine(
            MCPTriggerRequest(
                profile_id=profile_id,
                idempotency_key=key,
                vendor="剧本B-高额合规签批",
                amount=68500.0,
                faults=[],
            )
        )
    set_faults(FaultToggleRequest(faults=[FaultId.F12]))
    await EVENT_BUS.publish("chaos_updated", {"active_faults": ["F12"], "preset": "scenario_C"})
    return await _run_trigger_via_engine(
        MCPTriggerRequest(
            profile_id=profile_id,
            idempotency_key=key,
            vendor="剧本C-跨库篡改冲销",
            amount=19200.0,
            faults=[FaultId.F12],
        )
    )


@app.get("/api/audit/verify", dependencies=[Depends(require_demo_or_console_auth)])
async def verify_audit() -> Dict[str, Any]:
    bundles = await asyncio.to_thread(LEDGER.list_bundles)
    valid = await asyncio.to_thread(LEDGER.verify_audit_chain)
    return {
        "audit_chain_valid": valid,
        "bundles_count": len(bundles),
        "latest_bundle": bundles[-1].model_dump() if bundles else None,
    }


@app.get("/api/audit/bundles", dependencies=[Depends(require_demo_or_console_auth)])
async def list_audit_bundles(limit: int = 30) -> Dict[str, Any]:
    bundles = await asyncio.to_thread(LEDGER.list_bundles)
    valid = await asyncio.to_thread(LEDGER.verify_audit_chain)
    return {
        "audit_chain_valid": valid,
        "total": len(bundles),
        "items": [b.model_dump() for b in reversed(bundles[-limit:])],
    }


@app.post("/api/chaos/preset/weekend", dependencies=[Depends(require_demo_or_console_auth)])
async def trigger_weekend_chaos() -> Dict[str, Any]:
    res = enable_weekend_upgrade()
    await EVENT_BUS.publish("chaos_updated", {"active_faults": res["active_faults"], "preset": "weekend_upgrade"})
    return res


@app.post("/api/chaos/set", dependencies=[Depends(require_demo_or_console_auth)])
async def api_set_chaos(req: ChaosSetRequest) -> Dict[str, Any]:
    res = set_faults(FaultToggleRequest(faults=req.faults))
    await EVENT_BUS.publish("chaos_updated", {"active_faults": res["active_faults"], "preset": "custom"})
    return res


@app.post("/api/chaos/reset", dependencies=[Depends(require_demo_or_console_auth)])
async def trigger_chaos_reset() -> Dict[str, Any]:
    res = reset_chaos()
    await EVENT_BUS.publish("chaos_updated", {"active_faults": [], "preset": "clean"})
    return res


@app.get("/api/bench/results", dependencies=[Depends(require_demo_or_console_auth)])
@app.get("/api/benchmarks", dependencies=[Depends(require_demo_or_console_auth)])
async def get_bench_results() -> Dict[str, Any]:
    return await asyncio.to_thread(_load_disk_bench_results_sync)


def _collect_ecosystem_telemetry_sync() -> Dict[str, Any]:
    import importlib.metadata
    import redis as sync_redis

    def _pkg_ver(name: str) -> str:
        try:
            return importlib.metadata.version(name)
        except Exception:
            return "installed"

    redis_connected = False
    redis_ping_ms: Optional[float] = None
    if _CFG.redis_url:
        try:
            rcli = sync_redis.Redis.from_url(_CFG.redis_url, socket_timeout=1.5)
            t0 = time.perf_counter()
            if rcli.ping():
                redis_connected = True
                redis_ping_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            rcli.close()
        except Exception:
            redis_connected = False

    bundles = LEDGER.list_bundles()
    zero_token_bundles = sum(1 for b in bundles if b.tier_used == "Tier1_Compiled")
    evolved_zips = list(SKILLS_ROOT.rglob("*.skill.zip")) if SKILLS_ROOT.exists() else []
    evo_records_count = 0
    if SKILLS_ROOT.exists():
        for evo_file in SKILLS_ROOT.rglob("evolutions.json"):
            try:
                raw_evo = json.loads(locked_read_text(evo_file, "[]"))
                if isinstance(raw_evo, list):
                    evo_records_count += len(raw_evo)
                elif isinstance(raw_evo, dict):
                    evo_records_count += len(raw_evo.get("records") or raw_evo.get("entries") or raw_evo)
            except Exception:
                pass
    active_skill = _load_active_skill_sync(EVENT_BUS.active_profile_id or "dolibarr-erp-sync")
    topo = load_swarm_topology()
    all_checkpoints = CHECKPOINTER.list_all()
    total_checkpoints = len(all_checkpoints)
    persisted_resolved = sum(1 for r in all_checkpoints if r.status in {"APPROVED", "REJECTED"})
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "openjiuwen_version": _pkg_ver("openjiuwen"),
        "jiuwenswarm_version": f"agent_teams ({_pkg_ver('openjiuwen')})",
        "team_spec_swarmflow": {
            "team_name": topo.get("team_name", "beebridge-v4-swarm"),
            "dispatch_mode": "swarmflow",
            "roles": list((topo.get("roles") or {}).keys()),
            "active_roles": dict(EVENT_BUS.active_roles),
        },
        "in_process_messager": {
            "total_handoffs": EVENT_BUS.total_handoffs_count,
            "total_messager_events": EVENT_BUS.total_messager_events,
            "last_handoff_route": EVENT_BUS.last_handoff_route or "leader -> guardian",
            "recent_handoffs": list(EVENT_BUS.last_swarm_meta.get("role_handoffs", []))[-5:],
        },
        "budget_and_concurrency": {
            "budget_total": int(topo.get("token_budget", 50000)),
            "budget_spent": int(EVENT_BUS.last_swarm_meta.get("budget_spent", 0)),
            "budget_remaining": int(EVENT_BUS.last_swarm_meta.get("budget_remaining", topo.get("token_budget", 50000))),
            "max_concurrent_browsers": _CFG.max_concurrent_browsers,
            "active_browsers": get_active_browser_count(),
            "peak_browsers": get_peak_browser_count(),
            "peak_browsers_live": get_peak_browser_count("live"),
            "peak_browsers_twin": get_peak_browser_count("twin"),
            "active_idempotency_locks": active_idempotency_locks_count(),
        },
        "checkpointer_interrupt": {
            "backend": "redis7" if CHECKPOINTER.using_redis else "json_fallback",
            "redis_connected": redis_connected,
            "redis_ping_ms": redis_ping_ms,
            "pending_count": len(CHECKPOINTER.list_pending()),
            "total_checkpoints": total_checkpoints,
            "recoveries_count": min(total_checkpoints, persisted_resolved),
        },
        "evolution_and_skill_rail": {
            "active_skill_id": active_skill.skill_id,
            "active_skill_version": active_skill.version,
            "evolved_records_count": evo_records_count,
            "skill_zip_count": len(evolved_zips),
            "zero_token_hits": max(EVENT_BUS.zero_token_hits_count, zero_token_bundles),
        },
        "external_memory_and_vault": {
            "active_experiences": len(MEMORY_STORE.list_active()),
            "quarantined_experiences": len(MEMORY_STORE.list_quarantined()),
            "vault_masked_snapshots": max(EVENT_BUS.vault_masked_count, sum(1 for b in bundles if b.twin_verified)),
            "plaintext_leaks_blocked": 0,
        },
    }


@app.get("/api/ecosystem/telemetry", dependencies=[Depends(require_demo_or_console_auth)])
async def get_ecosystem_telemetry() -> Dict[str, Any]:
    return await asyncio.to_thread(_collect_ecosystem_telemetry_sync)


def _extract_ws_token(websocket: WebSocket) -> str:
    q_tok = (websocket.query_params.get("token") or websocket.query_params.get("api_key") or "").strip()
    if q_tok:
        return q_tok
    hdr_tok = (websocket.headers.get("x-api-key") or "").strip()
    if hdr_tok:
        return hdr_tok
    auth_hdr = (websocket.headers.get("authorization") or "").strip()
    if auth_hdr:
        scheme, _, cred = auth_hdr.partition(" ")
        if scheme.lower() == "bearer":
            return cred.strip()
    return ""


@app.websocket("/ws/events")
async def ws_events(websocket: WebSocket) -> None:
    if not _is_public_demo_mode():
        expected = _get_console_api_key()
        token = _extract_ws_token(websocket)
        if not expected or not token or not hmac.compare_digest(token, expected):
            await websocket.accept()
            await websocket.close(code=4401, reason="Unauthorized")
            return
    await EVENT_BUS.connect(websocket)
    try:
        await websocket.send_json(EVENT_BUS.snapshot_state())
        while True:
            msg = await websocket.receive_text()
            if msg.strip().lower() == "ping":
                await websocket.send_json({"event_type": "pong", "data": {}})
    except (WebSocketDisconnect, RuntimeError, OSError, ConnectionError):
        EVENT_BUS.disconnect(websocket)
