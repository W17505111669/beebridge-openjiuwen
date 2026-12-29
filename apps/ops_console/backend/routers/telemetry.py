"""控制面首页、健康检查、总览、台账、审计链、基准评测与 WebSocket 事件流路由。"""
from __future__ import annotations

import asyncio
import hmac
import logging
from typing import Any, Dict, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response

from apps.chaos_proxy.server import get_chaos_status
from apps.ops_console.backend import execution_service as svc
from apps.ops_console.backend.routers.approvals import actionable_approvals
from apps.ops_console.backend.api import (
    _get_console_api_key,
    _get_demo_rate_limit_per_min,
    _is_public_demo_mode,
    require_console_auth,
    require_demo_or_console_auth,
)
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import ERP_DB_NAME, TREASURY_DB_NAME
from packages.openjiuwen_legacy_mcp.metrics import render_prometheus_metrics
from packages.openjiuwen_legacy_mcp.storage_utils import locked_read_text
from packages.openjiuwen_legacy_mcp.tier1_compiled import get_peak_browser_count
from packages.openjiuwen_legacy_mcp.user_settings import load_user_settings
from packages.swarm_agents.swarmflow_entry import load_swarm_topology
from packages.twin_sandbox.profiles import list_target_profiles

logger = logging.getLogger(__name__)
router = APIRouter(tags=["telemetry"])


def _api() -> Any:
    from apps.ops_console.backend import api as ops_api

    return ops_api


@router.get("/", response_class=HTMLResponse)
async def get_console_ui() -> str:
    dist_index = _api().FRONTEND_DIST_DIR / "index.html"
    target = dist_index if dist_index.exists() else _api().FRONTEND_HTML
    return await asyncio.to_thread(target.read_text, "utf-8")


@router.get("/metrics")
async def prometheus_metrics() -> Response:
    payload, content_type = render_prometheus_metrics()
    return Response(content=payload, media_type=content_type)


@router.get("/api/health")
async def health_check(request: Request) -> Dict[str, Any]:
    from .desktop_batches import enabled as desktop_batches_enabled
    pub = _is_public_demo_mode()
    local_desktop = _api()._is_local_desktop_mode()
    user_cfg = await asyncio.to_thread(load_user_settings, _api().RUNTIME_DIR)
    surface = getattr(request.state, "console_scope", "main")
    return {
        "status": "ok",
        "version": _api().app.version,
        "console_scope": surface,
        "plans_enabled": getattr(request.state, "plans_enabled", True) and surface not in {"nocode","binding","orders"},
        "desktop_batches_enabled": surface == "main" and desktop_batches_enabled(),
        "auth_required": bool(_get_console_api_key()) and not pub and not local_desktop,
        "public_demo_mode": pub,
        "local_desktop_mode": local_desktop,
        "browser_mode": user_cfg.browser_mode,
        "demo_rate_limit_per_min": _get_demo_rate_limit_per_min(),
    }



@router.get("/api/auth/verify", dependencies=[Depends(require_console_auth)])
async def verify_console_auth() -> Dict[str, Any]:
    return {"authenticated": True}



@router.get("/api/overview", dependencies=[Depends(require_demo_or_console_auth)])
async def get_overview(profile_id: str = "", app_type: str = "web") -> Dict[str, Any]:
    eff_profile = profile_id.strip() or _api().EVENT_BUS.active_profile_id or "dolibarr-erp-sync"
    requested_profile = profile_id.strip()
    if requested_profile:
        prod_shot, som_shot = await asyncio.to_thread(
            _api().EVENT_BUS.get_profile_screenshots,
            ("desktop:" if app_type == "desktop" else "") + requested_profile,
            runtime_dir=_api().RUNTIME_DIR,
        )
    else:
        prod_shot = _api().EVENT_BUS.latest_prod_screenshot_b64
        som_shot = _api().EVENT_BUS.latest_twin_som_screenshot_b64
    topo = await asyncio.to_thread(load_swarm_topology)
    chaos = get_chaos_status()
    checkpointer_available = True
    try:
        pending = await _api().CHECKPOINTER.alist_pending()
    except Exception as exc:
        logger.debug("Checkpointer unavailable during /api/overview: %s", exc)
        checkpointer_available = False
        pending = []
    actionable = await asyncio.to_thread(actionable_approvals, pending)
    bundles = await asyncio.to_thread(_api().LEDGER.list_bundles)
    audit_ok = await asyncio.to_thread(_api().LEDGER.verify_audit_chain)
    profiles = await asyncio.to_thread(list_target_profiles, _api().RUNTIME_DIR / "profiles")
    erp_live, treasury_live, exp_live = await asyncio.gather(
        asyncio.to_thread(svc._safe_query_rows_sync, ERP_DB_NAME, 50),
        asyncio.to_thread(svc._safe_query_rows_sync, TREASURY_DB_NAME, 50),
        asyncio.to_thread(svc._safe_query_expense_sync, 50),
    )
    return {
        "team_name": topo["team_name"],
        "swarm_roles": topo["roles"],
        "active_profile_id": eff_profile,
        "profiles_count": len(profiles),
        "active_faults": chaos["active_faults"],
        "pending_approvals": actionable["items"],
        "review_required": actionable["review_required"],
        "audit_chain_valid": audit_ok,
        "audit_bundles_count": len(bundles),
        "live_erp_count": len(erp_live["rows"]),
        "live_treasury_count": len(treasury_live["rows"]),
        "mariadb_available": erp_live["available"] and treasury_live["available"],
        "checkpointer_available": checkpointer_available,
        "expense_portal_count": len(exp_live["rows"]),
        "expense_portal_available": exp_live["available"],
        "active_roles": dict(_api().EVENT_BUS.active_roles),
        "cumulative_prompt_tokens": _api().EVENT_BUS.cumulative_prompt_tokens,
        "cumulative_completion_tokens": _api().EVENT_BUS.cumulative_completion_tokens,
        "last_run_summary": await asyncio.to_thread(_api().EVENT_BUS.current_summary),
        "last_twin_verification": _api().EVENT_BUS.twin_verification_for(eff_profile, app_type),
        "last_swarm_meta": dict(_api().EVENT_BUS.last_swarm_meta),
        "peak_browsers_live": get_peak_browser_count("live"),
        "peak_browsers_twin": get_peak_browser_count("twin"),
        "latest_prod_screenshot_b64": prod_shot,
        "latest_twin_som_screenshot_b64": som_shot,
    }


@router.get("/api/runs", dependencies=[Depends(require_demo_or_console_auth)])
async def list_runs_api(
    profile_id: str = "", limit: int = 30, history: Literal["latest", "events"] = "latest", app_type: str = "",
) -> Dict[str, Any]:
    rows = await asyncio.to_thread(svc.list_run_history, profile_id, limit, history, app_type)
    return {"profile_id": profile_id, "count": len(rows), "items": rows}


@router.get("/api/ledger/live", dependencies=[Depends(require_demo_or_console_auth)])
async def get_live_ledger(limit: int = 30, profile_id: str = "dolibarr-erp-sync") -> Dict[str, Any]:
    if profile_id == "legacy-expense-portal":
        exp = await asyncio.to_thread(svc._safe_query_expense_sync, limit)
        return {
            "profile_id": profile_id,
            "mode": "expense_sqlite",
            "available": exp["available"],
            "rows": exp["rows"],
            "erp_rows": exp["rows"],
            "treasury_rows": [],
            "error": exp["error"],
        }
    if profile_id != "dolibarr-erp-sync":
        runs = await asyncio.to_thread(svc.list_run_history, profile_id, limit)
        return {
            "profile_id": profile_id,
            "mode": "run_history",
            "available": True,
            "rows": runs,
            "erp_rows": runs,
            "treasury_rows": [],
            "error": "",
        }
    erp, treasury = await asyncio.gather(
        asyncio.to_thread(svc._safe_query_rows_sync, ERP_DB_NAME, limit),
        asyncio.to_thread(svc._safe_query_rows_sync, TREASURY_DB_NAME, limit),
    )
    return {
        "profile_id": profile_id,
        "mode": "dual_mariadb",
        "available": erp["available"] and treasury["available"],
        "erp_rows": erp["rows"],
        "treasury_rows": treasury["rows"],
        "error": erp["error"] or treasury["error"],
    }


@router.get("/api/skills/current", dependencies=[Depends(require_demo_or_console_auth)])
async def get_current_skill(profile_id: str = "dolibarr-erp-sync") -> Dict[str, Any]:
    try:
        skill = await asyncio.to_thread(svc._load_active_skill_sync, profile_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, detail={"error_code":"PROFILE_NOT_FOUND", "message":"应用已移除或尚未登记。"}) from exc
    skill_md_path = _api().SKILLS_ROOT / profile_id / "SKILL.md"
    skill_md = await asyncio.to_thread(locked_read_text, skill_md_path, "")
    return {
        "profile_id": profile_id,
        "skill": skill.model_dump(),
        "skill_md": skill_md,
        "memory_active_count": len(_api().MEMORY_STORE.list_active()),
        "memory_quarantined_count": len(_api().MEMORY_STORE.list_quarantined()),
    }



@router.get("/api/audit/verify", dependencies=[Depends(require_demo_or_console_auth)])
async def verify_audit() -> Dict[str, Any]:
    bundles = await asyncio.to_thread(_api().LEDGER.list_bundles)
    valid = await asyncio.to_thread(_api().LEDGER.verify_audit_chain)
    return {
        "audit_chain_valid": valid,
        "bundles_count": len(bundles),
        "latest_bundle": bundles[-1].model_dump() if bundles else None,
    }


@router.get("/api/audit/bundles", dependencies=[Depends(require_demo_or_console_auth)])
async def list_audit_bundles(limit: int = 30) -> Dict[str, Any]:
    bundles = await asyncio.to_thread(_api().LEDGER.list_bundles)
    valid = await asyncio.to_thread(_api().LEDGER.verify_audit_chain)
    return {
        "audit_chain_valid": valid,
        "total": len(bundles),
        "items": [b.model_dump() for b in reversed(bundles[-limit:])],
    }



@router.get("/api/bench/results", dependencies=[Depends(require_demo_or_console_auth)])
@router.get("/api/benchmarks", dependencies=[Depends(require_demo_or_console_auth)])
async def get_bench_results(summary_only: bool = False) -> Dict[str, Any]:
    data = await asyncio.to_thread(svc._load_disk_bench_results_sync)
    if not summary_only:
        return data
    slim: Dict[str, Any] = {}
    for k, v in data.items():
        if k in {"records", "raw_records", "details", "per_order_results"} and isinstance(v, list):
            slim[f"{k}_count"] = len(v)
        elif isinstance(v, dict):
            sub = {}
            for sk, sv in v.items():
                if sk in {"records", "raw_records", "details", "per_order_results"} and isinstance(sv, list):
                    sub[f"{sk}_count"] = len(sv)
                else:
                    sub[sk] = sv
            slim[k] = sub
        else:
            slim[k] = v
    slim["summary_only"] = True
    return slim



@router.get("/api/ecosystem/telemetry", dependencies=[Depends(require_demo_or_console_auth)])
async def get_ecosystem_telemetry() -> Dict[str, Any]:
    return await asyncio.to_thread(svc._collect_ecosystem_telemetry_sync)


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


@router.websocket("/ws/events")
async def ws_events(websocket: WebSocket) -> None:
    if not _is_public_demo_mode() and not _api()._is_local_desktop_mode():
        expected = _get_console_api_key()
        token = _extract_ws_token(websocket)
        if not expected or not token or not hmac.compare_digest(token, expected):
            await websocket.accept()
            await websocket.close(code=4401, reason="Unauthorized")
            return
    await _api().EVENT_BUS.connect(websocket)
    try:
        await websocket.send_json(_api().EVENT_BUS.snapshot_state())
        while True:
            msg = await websocket.receive_text()
            if msg.strip().lower() == "ping":
                await websocket.send_json({"event_type": "pong", "data": {}})
    except (WebSocketDisconnect, RuntimeError, OSError, ConnectionError):
        _api().EVENT_BUS.disconnect(websocket)
