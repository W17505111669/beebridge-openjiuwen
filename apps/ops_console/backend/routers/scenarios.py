"""MCP 触发、一键演练剧本、混沌开关与环境重置路由。"""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Dict, List, Literal

from fastapi import APIRouter, Depends, HTTPException

from apps.chaos_proxy.server import FaultToggleRequest, enable_weekend_upgrade, reset_chaos, set_faults
from apps.ops_console.backend import execution_service as svc
from apps.ops_console.backend.api import (
    ChaosSetRequest,
    MCPTriggerRequest,
    require_console_auth,
    require_demo_or_console_auth,
)
from packages.openjiuwen_legacy_mcp.distributed_state import IdempotencyConflictError
from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId

logger = logging.getLogger(__name__)
router = APIRouter(tags=["scenarios"])


def _api() -> Any:
    from apps.ops_console.backend import api as ops_api

    return ops_api


@router.get("/api/tutorial/status", dependencies=[Depends(require_demo_or_console_auth)])
async def get_tutorial_status() -> Dict[str, Any]:
    """探测免 Docker 内置报销门户与 Dolibarr Docker 靶场状态（只读非侵入）。"""
    return await asyncio.to_thread(svc.check_tutorial_sandboxes_status)


@router.post("/api/tutorial/start-local-sandbox", dependencies=[Depends(require_demo_or_console_auth)])
async def start_local_tutorial_sandbox() -> Dict[str, Any]:
    """按需自动拉起免 Docker 的本地内置报销门户 (:8104) 并返回状态。"""
    start_res = await asyncio.to_thread(svc.ensure_local_expense_portal_running)
    sandboxes = await asyncio.to_thread(svc.check_tutorial_sandboxes_status)
    return {
        **start_res,
        "sandboxes": sandboxes,
    }


@router.post("/api/metrics/reset", dependencies=[Depends(require_console_auth)])
async def reset_console_metrics() -> Dict[str, Any]:
    _api().EVENT_BUS.reset_metrics()
    return {"status": "reset"}


@router.post("/api/demo/reset", dependencies=[Depends(require_console_auth)])
async def reset_demo_environment() -> Dict[str, Any]:
    """一键清理非基线压测脏单据、重置混沌开关并清空面板实时遥测缓存（离线组件自动降级，不返回 500）。"""
    from scripts.cleanup_dirty_records import cleanup_dirty_records, cleanup_expense_portal_records

    warnings: List[str] = []
    mariadb_cleaned = True
    try:
        cleanup_summary: Dict[str, Any] = await asyncio.to_thread(cleanup_dirty_records)
    except Exception as exc:
        mariadb_cleaned = False
        logger.warning("demo/reset MariaDB cleanup skipped (offline): %s", exc)
        cleanup_summary = {"skipped": True, "error": str(exc)}
        warnings.append(f"mariadb_cleanup_skipped: {exc}")

    expense_cleaned = True
    try:
        expense_summary: Dict[str, Any] = await asyncio.to_thread(cleanup_expense_portal_records)
    except Exception as exc:
        expense_cleaned = False
        logger.warning("demo/reset expense portal cleanup skipped: %s", exc)
        expense_summary = {"skipped": True, "error": str(exc)}
        warnings.append(f"expense_cleanup_skipped: {exc}")

    for prof_dir_name in ("dolibarr-erp-sync", "legacy-expense-portal"):
        compiled = _api().SKILLS_ROOT / prof_dir_name / "compiled_skill.json"
        if compiled.exists():
            try:
                compiled.unlink()
            except OSError as exc:
                logger.warning("Failed to unlink compiled skill %s: %s", compiled, exc)
                warnings.append(f"skill_unlink_failed:{prof_dir_name}")
    chaos_res = reset_chaos()
    _api().EVENT_BUS.reset_metrics()
    _api().EVENT_BUS.latest_prod_screenshot_b64 = ""
    _api().EVENT_BUS.latest_twin_som_screenshot_b64 = ""
    await _api().EVENT_BUS.publish("chaos_updated", {"active_faults": [], "preset": "demo_reset"})
    await _api().EVENT_BUS.publish("demo_reset", {"cleanup": cleanup_summary, "expense_cleanup": expense_summary, "warnings": warnings})
    return {
        "status": "reset" if not warnings else "partial_reset",
        "mariadb_cleaned": mariadb_cleaned,
        "expense_cleaned": expense_cleaned,
        "warnings": warnings,
        "cleanup": cleanup_summary,
        "expense_cleanup": expense_summary,
        "chaos": chaos_res,
    }



@router.post("/api/mcp/trigger", dependencies=[Depends(require_demo_or_console_auth)])
async def trigger_mcp(req: MCPTriggerRequest) -> Dict[str, Any]:
    try:
        return await svc._run_trigger_via_engine(req)
    except IdempotencyConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={"error_code": "IDEMPOTENCY_CONFLICT", "message": str(exc)},
        ) from exc


@router.post("/api/scenarios/{scenario_id}", dependencies=[Depends(require_demo_or_console_auth)])
async def trigger_preset_scenario(
    scenario_id: Literal["A", "B", "C"],
    profile_id: str = "dolibarr-erp-sync",
) -> Dict[str, Any]:
    """一键演练剧本入口：A=F02+F08断网孪生自愈，B=高额挂起HITL，C=F12跨库篡改Saga冲销（支持双异构靶场）。"""
    prefix = "EXP" if profile_id != "dolibarr-erp-sync" else "SCN"
    key = f"{prefix}-{scenario_id}-{uuid.uuid4().hex[:6].upper()}"
    if scenario_id == "A":
        set_faults(FaultToggleRequest(faults=[FaultId.F02, FaultId.F08]))
        await _api().EVENT_BUS.publish("chaos_updated", {"active_faults": ["F02", "F08"], "preset": "scenario_A"})
        return await svc._run_trigger_via_engine(
            MCPTriggerRequest(
                profile_id=profile_id,
                idempotency_key=key,
                tax_id="DEMO-A",
                vendor="剧本A-孪生自愈采购",
                amount=15800.0,
                faults=[FaultId.F02, FaultId.F08],
            )
        )
    if scenario_id == "B":
        reset_chaos()
        await _api().EVENT_BUS.publish("chaos_updated", {"active_faults": [], "preset": "scenario_B"})
        return await svc._run_trigger_via_engine(
            MCPTriggerRequest(
                profile_id=profile_id,
                idempotency_key=key,
                tax_id="DEMO-B",
                vendor="剧本B-高额合规签批",
                amount=68500.0,
                faults=[],
            )
        )
    set_faults(FaultToggleRequest(faults=[FaultId.F12]))
    await _api().EVENT_BUS.publish("chaos_updated", {"active_faults": ["F12"], "preset": "scenario_C"})
    return await svc._run_trigger_via_engine(
        MCPTriggerRequest(
            profile_id=profile_id,
            idempotency_key=key,
            tax_id="DEMO-C",
            vendor="剧本C-跨库篡改冲销",
            amount=19200.0,
            faults=[FaultId.F12],
        )
    )



@router.post("/api/chaos/preset/weekend", dependencies=[Depends(require_demo_or_console_auth)])
async def trigger_weekend_chaos() -> Dict[str, Any]:
    res = enable_weekend_upgrade()
    await _api().EVENT_BUS.publish("chaos_updated", {"active_faults": res["active_faults"], "preset": "weekend_upgrade"})
    return res


@router.post("/api/chaos/set", dependencies=[Depends(require_demo_or_console_auth)])
async def api_set_chaos(req: ChaosSetRequest) -> Dict[str, Any]:
    res = set_faults(FaultToggleRequest(faults=req.faults))
    await _api().EVENT_BUS.publish("chaos_updated", {"active_faults": res["active_faults"], "preset": "custom"})
    return res


@router.post("/api/chaos/reset", dependencies=[Depends(require_demo_or_console_auth)])
async def trigger_chaos_reset() -> Dict[str, Any]:
    res = reset_chaos()
    await _api().EVENT_BUS.publish("chaos_updated", {"active_faults": [], "preset": "clean"})
    return res


