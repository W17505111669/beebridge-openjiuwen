"""蜂桥 4.0 控制面领域执行与遥测聚合服务（从 api.py 剥离，保持传输层精简）。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Dict, Optional

from fastapi import HTTPException
import httpx
import redis.exceptions
import pymysql
from playwright.async_api import Error as PlaywrightError

from apps.chaos_proxy.server import get_active_interceptor
from apps.legacy_expense_portal.server import query_expense_records
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    build_dolibarr_baseline_skill,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.errors import BeeBridgeError
from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import (
    AuditBundle,
    CompiledSkillSpec,
    ExecutionTraceEvent,
    TargetSystemProfile,
)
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
from packages.twin_sandbox.profiles import list_target_profiles, load_target_profile

logger = logging.getLogger(__name__)


def _api() -> Any:
    from apps.ops_console.backend import api as ops_api

    return ops_api


def _cfg() -> Any:
    return _api()._CFG


def _build_workflow_engine() -> BeeBridgeWorkflowEngine:
    return BeeBridgeWorkflowEngine(
        runtime_dir=_api().RUNTIME_DIR,
        skills_root=_api().SKILLS_ROOT,
        checkpointer=_api().CHECKPOINTER,
        audit_ledger=_api().LEDGER,
        memory_store=_api().MEMORY_STORE,
    )


def _build_swarm_orchestrator() -> BeeBridgeSwarmOrchestrator:
    return BeeBridgeSwarmOrchestrator(
        runtime_dir=_api().RUNTIME_DIR,
        skills_root=_api().SKILLS_ROOT,
        checkpointer=_api().CHECKPOINTER,
        audit_ledger=_api().LEDGER,
        memory_store=_api().MEMORY_STORE,
    )


def _safe_query_rows_sync(db_name: str, limit: int = 25) -> Dict[str, Any]:
    try:
        rows = query_dolibarr_records(db_name)[:limit]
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
    all_profs = {p.profile_id: p for p in list_target_profiles(_api().RUNTIME_DIR / "profiles")}
    if profile_id in all_profs:
        return all_profs[profile_id]
    return load_target_profile(profile_id)


def _load_active_skill_sync(profile_id: str = "dolibarr-erp-sync") -> CompiledSkillSpec:
    compiled_file = _api().SKILLS_ROOT / profile_id / "compiled_skill.json"
    if compiled_file.exists():
        return CompiledSkillSpec.model_validate_json(locked_read_text(compiled_file))
    if profile_id == "dolibarr-erp-sync":
        return build_dolibarr_baseline_skill(_api()._CFG.dolibarr_erp_url)
    prof = _resolve_profile_sync(profile_id)
    base_url = _api()._CFG.legacy_expense_portal_url if profile_id == "legacy-expense-portal" else prof.base_url
    return build_profile_baseline_skill(prof, base_url=base_url)


def _load_disk_bench_results_sync() -> Dict[str, Any]:
    sota_path = _api().REPO_ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_external_sota.json"
    external_sota: Dict[str, Any] = {}
    if sota_path.exists():
        try:
            external_sota = json.loads(locked_read_text(sota_path, "{}"))
        except (OSError, json.JSONDecodeError, ValueError):
            external_sota = {}
    candidates = [
        _api().REPO_ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_results.json",
        _api().REPO_ROOT / "docs" / "bench" / "chaosbench_results.json",
        _api().RUNTIME_DIR / "chaosbench_results.json",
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
        _api().EVENT_BUS.publish_nowait(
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
        await _api().EVENT_BUS.publish(ev_type, data)

    return WorkflowHooks(publish_event=_publish, on_trace=_on_trace)


async def _execute_heterogeneous_profile(req: Any) -> Dict[str, Any]:
    profile_id = req.profile_id or "legacy-expense-portal"
    prof = await asyncio.to_thread(_resolve_profile_sync, profile_id)
    base_url = (
        (os.getenv("LEGACY_EXPENSE_PORTAL_URL") or _api()._CFG.legacy_expense_portal_url).rstrip("/")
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
    _api().EVENT_BUS.active_profile_id = profile_id

    await _api().EVENT_BUS.publish(
        "run_started",
        {"run_id": eff_run, "profile_id": profile_id, "tool_name": tool_name, "idempotency_key": eff_key, "vendor": req.vendor, "amount": float(req.amount), "tax_id": req.tax_id, "role": "leader", "role_status": "RUNNING"},
    )
    await _api().EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "leader", "to_role": "guardian", "event": "policy_check_request", "role": "guardian", "role_status": "RUNNING"})

    pol = PolicyEngine(high_amount_threshold=_api()._CFG.high_amount_threshold)
    approver_sig = "auto_policy_allow"
    if pol.evaluate(tool_name, amount=float(req.amount)) == "ask":
        approved = False
        if req.approved_interrupt_id:
            try:
                rec = await _api().CHECKPOINTER.aget(req.approved_interrupt_id)
                if rec.status == "APPROVED":
                    approved = True
                    approver_sig = rec.approver_signature or f"approved:{req.approved_interrupt_id}"
            except KeyError:
                logger.warning("Approved interrupt_id %s not found in checkpointer", req.approved_interrupt_id)
        if not approved:
            rec = await _api().CHECKPOINTER.asuspend(
                run_id=eff_run,
                idempotency_key=eff_key,
                tool_name=tool_name,
                reason=f"[{profile_id}] High-amount control: amount={req.amount:.2f} >= {_api()._CFG.high_amount_threshold:.2f}",
                risk_level="high",
                step_index=6,
                payload={"idempotency_key": eff_key, "vendor": req.vendor, "amount": float(req.amount), "tax_id": req.tax_id, "profile_id": profile_id},
            )
            _api()._INTERRUPT_FAULTS[rec.interrupt_id] = list(faults)
            _api()._INTERRUPT_PROFILES[rec.interrupt_id] = profile_id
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
            await _api().EVENT_BUS.publish("interrupt_pending", pending_out)
            return pending_out

    await _api().EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "guardian", "to_role": "runner", "event": "execute_tier1_request", "role": "runner", "role_status": "RUNNING"})
    vault = CredentialVault(master_key=_api()._CFG.credential_vault_key)
    pwd_handle = vault.put_secret(f"{profile_id}_pwd", _api()._CFG.expense_portal_password)
    active_skill = await asyncio.to_thread(_load_active_skill_sync, profile_id)
    hooks = _make_ws_hooks()
    res = await execute_profile_order_with_twin(
        prof,
        {"idempotency_key": eff_key, "vendor": req.vendor, "amount": float(req.amount), "tax_id": req.tax_id},
        vault=vault,
        secret_handle=pwd_handle,
        skills_root=_api().SKILLS_ROOT,
        skill=active_skill,
        base_url=base_url,
        chaos_faults=faults,
        headless=_api()._CFG.playwright_headless,
        capture_screenshots=True,
        include_screenshot_b64=True,
        on_trace=hooks.on_trace,
    )
    if res["healed"] and res.get("heal_meta"):
        hm = res["heal_meta"]
        await _api().EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "runner", "to_role": "scout", "event": "capture_twin_snapshot_request", "role": "scout", "role_status": "RUNNING"})
        await _api().EVENT_BUS.publish(
            "twin_snapshot_ready",
            {"run_id": eff_run, "profile_id": profile_id, "snapshot_id": hm.get("snapshot_id", ""), "som_marks_count": hm.get("som_marks_count", 0), "som_screenshot_b64": hm.get("som_screenshot_b64", ""), "role": "scout", "role_status": "COMPLETED"},
        )
        await _api().EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "scout", "to_role": "weaver", "event": "heal_in_twin_request", "role": "weaver", "role_status": "RUNNING"})
        await _api().EVENT_BUS.publish(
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
        await _api().EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "weaver", "to_role": "runner", "event": "replay_healed_skill_request", "role": "runner", "role_status": "RUNNING"})

    await _api().EVENT_BUS.publish("swarm_handoff", {"run_id": eff_run, "from_role": "runner", "to_role": "auditor", "event": "reconcile_and_audit_request", "role": "auditor", "role_status": "RUNNING"})

    if FaultId.F12 in faults:
        void_res = await void_profile_record_via_ui(prof, base_url, eff_key, vault, pwd_handle, detail_url=res.get("detail_url", ""), headless=_api()._CFG.playwright_headless)
        bundle = _api().LEDGER.append(
            AuditBundle(run_id=eff_run, idempotency_key=eff_key, tool_name=tool_name, tier_used="Tier2_Twin_Multimodal" if res["healed"] else "Tier1_Compiled", twin_verified=True, reconciliation_rate=0.0, approver_signature=f"saga_rolled_back:{approver_sig}")
        )
        _api().MEMORY_STORE.record_outcome(signature=f"{profile_id}:submit", skill_id=profile_id, fault_type="RECON_FAIL", success=False)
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
        await _api().EVENT_BUS.publish("saga_rolled_back", out)
        return out

    bundle = _api().LEDGER.append(
        AuditBundle(run_id=eff_run, idempotency_key=eff_key, tool_name=tool_name, tier_used="Tier2_Twin_Multimodal" if res["healed"] else "Tier1_Compiled", twin_verified=True, reconciliation_rate=res["reconciliation_rate"], dom_diff=res.get("diff_lines", []), approver_signature=approver_sig)
    )
    _api().MEMORY_STORE.record_outcome(signature=f"{profile_id}:submit", skill_id=profile_id, fault_type="DRIFT_HEALED" if res["healed"] else "NONE", success=True)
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
    await _api().EVENT_BUS.publish("run_completed", final_out)
    return final_out


async def _run_trigger_via_engine(req: Any) -> Dict[str, Any]:
    _api().EVENT_BUS.bind_loop()
    _api().EVENT_BUS.active_profile_id = req.profile_id or "dolibarr-erp-sync"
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
            _api()._INTERRUPT_FAULTS[str(out["interrupt_id"])] = list(req.faults)
            _api()._INTERRUPT_PROFILES[str(out["interrupt_id"])] = "dolibarr-erp-sync"
        return out
    except BeeBridgeError as exc:
        await _api().EVENT_BUS.publish(
            "run_failed",
            {"error_code": exc.code.value, "error": str(exc), "role": "leader", "role_status": "FAILED"},
        )
        raise HTTPException(
            status_code=422,
            detail={"error_code": exc.code.value, "message": str(exc), "details": exc.details},
        ) from exc
    except (httpx.HTTPError, pymysql.MySQLError, redis.exceptions.RedisError, OSError, TimeoutError) as exc:
        await _api().EVENT_BUS.publish(
            "run_failed",
            {"error_code": "INFRA_UNAVAILABLE", "error": str(exc), "role": "leader", "role_status": "FAILED"},
        )
        raise HTTPException(
            status_code=503,
            detail={"error_code": "INFRA_UNAVAILABLE", "message": str(exc)},
        ) from exc
    except (PlaywrightError, RuntimeError, ValueError, KeyError) as exc:
        await _api().EVENT_BUS.publish(
            "run_failed",
            {"error_code": "WORKFLOW_EXECUTION_ERROR", "error": str(exc), "role": "leader", "role_status": "FAILED"},
        )
        raise HTTPException(
            status_code=500,
            detail={"error_code": "WORKFLOW_EXECUTION_ERROR", "message": str(exc)},
        ) from exc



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
    if _api()._CFG.redis_url:
        try:
            rcli = sync_redis.Redis.from_url(_api()._CFG.redis_url, socket_timeout=1.5)
            t0 = time.perf_counter()
            if rcli.ping():
                redis_connected = True
                redis_ping_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            rcli.close()
        except Exception:
            redis_connected = False

    bundles = _api().LEDGER.list_bundles()
    zero_token_bundles = sum(1 for b in bundles if b.tier_used == "Tier1_Compiled")
    evolved_zips = list(_api().SKILLS_ROOT.rglob("*.skill.zip")) if _api().SKILLS_ROOT.exists() else []
    evo_records_count = 0
    if _api().SKILLS_ROOT.exists():
        for evo_file in _api().SKILLS_ROOT.rglob("evolutions.json"):
            try:
                raw_evo = json.loads(locked_read_text(evo_file, "[]"))
                if isinstance(raw_evo, list):
                    evo_records_count += len(raw_evo)
                elif isinstance(raw_evo, dict):
                    evo_records_count += len(raw_evo.get("records") or raw_evo.get("entries") or raw_evo)
            except Exception:
                logger.warning("Failed to parse evolution history %s", evo_file, exc_info=True)
    active_skill = _load_active_skill_sync(_api().EVENT_BUS.active_profile_id or "dolibarr-erp-sync")
    topo = load_swarm_topology()
    all_checkpoints = _api().CHECKPOINTER.list_all()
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
            "active_roles": dict(_api().EVENT_BUS.active_roles),
        },
        "in_process_messager": {
            "total_handoffs": _api().EVENT_BUS.total_handoffs_count,
            "total_messager_events": _api().EVENT_BUS.total_messager_events,
            "last_handoff_route": _api().EVENT_BUS.last_handoff_route or "leader -> guardian",
            "recent_handoffs": list(_api().EVENT_BUS.last_swarm_meta.get("role_handoffs", []))[-5:],
        },
        "budget_and_concurrency": {
            "budget_total": int(topo.get("token_budget", 50000)),
            "budget_spent": int(_api().EVENT_BUS.last_swarm_meta.get("budget_spent", 0)),
            "budget_remaining": int(_api().EVENT_BUS.last_swarm_meta.get("budget_remaining", topo.get("token_budget", 50000))),
            "max_concurrent_browsers": _api()._CFG.max_concurrent_browsers,
            "active_browsers": get_active_browser_count(),
            "peak_browsers": get_peak_browser_count(),
            "peak_browsers_live": get_peak_browser_count("live"),
            "peak_browsers_twin": get_peak_browser_count("twin"),
            "active_idempotency_locks": active_idempotency_locks_count(),
        },
        "checkpointer_interrupt": {
            "backend": "redis7" if _api().CHECKPOINTER.using_redis else "json_fallback",
            "redis_connected": redis_connected,
            "redis_ping_ms": redis_ping_ms,
            "pending_count": len(_api().CHECKPOINTER.list_pending()),
            "total_checkpoints": total_checkpoints,
            "recoveries_count": min(total_checkpoints, persisted_resolved),
        },
        "evolution_and_skill_rail": {
            "active_skill_id": active_skill.skill_id,
            "active_skill_version": active_skill.version,
            "evolved_records_count": evo_records_count,
            "skill_zip_count": len(evolved_zips),
            "zero_token_hits": max(_api().EVENT_BUS.zero_token_hits_count, zero_token_bundles),
        },
        "external_memory_and_vault": {
            "active_experiences": len(_api().MEMORY_STORE.list_active()),
            "quarantined_experiences": len(_api().MEMORY_STORE.list_quarantined()),
            "vault_masked_snapshots": max(_api().EVENT_BUS.vault_masked_count, sum(1 for b in bundles if b.twin_verified)),
            "plaintext_leaks_blocked": 0,
        },
    }


