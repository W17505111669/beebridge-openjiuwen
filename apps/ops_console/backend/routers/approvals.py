"""HITL 审批列表与 Maker-Checker 续跑路由。"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
import pymysql
from playwright.async_api import Error as PlaywrightError
import redis.exceptions

from apps.ops_console.backend import execution_service as svc
from apps.ops_console.backend.api import (
    MCPTriggerRequest,
    ResumeRequest,
    require_approver_auth,
    require_demo_or_console_auth,
)
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle

logger = logging.getLogger(__name__)
router = APIRouter(tags=["approvals"])


def _api() -> Any:
    from apps.ops_console.backend import api as ops_api

    return ops_api


@router.get("/api/approvals", dependencies=[Depends(require_demo_or_console_auth)])
async def list_approvals() -> Dict[str, Any]:
    try:
        items = await _api().CHECKPOINTER.alist_pending()
        return {"items": [r.model_dump() for r in items], "checkpointer_available": True}
    except (redis.exceptions.RedisError, OSError, RuntimeError, TimeoutError) as exc:
        logger.warning("GET /api/approvals checkpointer offline fallback: %s", exc)
        try:
            fallback_items = await asyncio.to_thread(_api().CHECKPOINTER.list_pending)
        except Exception as fallback_exc:
            logger.warning("GET /api/approvals local fallback failed: %s", fallback_exc)
            fallback_items = []
        return {
            "items": [r.model_dump() for r in fallback_items],
            "checkpointer_available": False,
            "warning": f"Checkpointer offline fallback active: {exc}",
        }



@router.post("/api/approvals/{interrupt_id}/resume")
async def resume_approval(
    interrupt_id: str,
    req: ResumeRequest,
    approver_role: str = Depends(require_approver_auth),
) -> Dict[str, Any]:
    _api().EVENT_BUS.bind_loop()
    try:
        rec = await _api().CHECKPOINTER.aresume_from_interrupt(
            interrupt_id,
            req.decision,
            req.approver_id,
            req.comment,
            approver_role=approver_role,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown interrupt_id: {interrupt_id}") from exc
    except TimeoutError as exc:
        raise HTTPException(
            status_code=410,
            detail={"error_code": "INTERRUPT_EXPIRED", "message": str(exc)},
        ) from exc

    exec_result: Optional[Dict[str, Any]] = None
    void_result: Optional[Dict[str, Any]] = None
    payload = dict(rec.payload or {})
    if req.auto_execute and payload.get("app_type") == "desktop":
        if rec.status == "APPROVED":
            from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent

            agent = DesktopAutoAgent(skills_root=_api().SKILLS_ROOT, audit_ledger=_api().LEDGER)
            d_res = await agent.auto_run(
                title_regex=str(payload.get("title_regex") or ""),
                profile_id=str(payload.get("profile_id") or ""),
                goal=str(payload.get("goal") or ""),
                params=dict(payload.get("params") or {}),
                approved=True,
                dry_run_dialog_cancel=bool(payload.get("dry_run_dialog_cancel", False)),
            )
            exec_result = d_res.to_dict()
            if exec_result.get("snapshot_b64"):
                _api().EVENT_BUS.latest_prod_screenshot_b64 = str(exec_result["snapshot_b64"])
            if exec_result.get("som_screenshot_b64"):
                _api().EVENT_BUS.latest_twin_som_screenshot_b64 = str(exec_result["som_screenshot_b64"])
            await asyncio.to_thread(
                svc.append_run_history,
                {
                    "run_id": d_res.run_id,
                    "profile_id": d_res.profile_id,
                    "app_type": "desktop",
                    "idempotency_key": rec.idempotency_key,
                    "status": d_res.status,
                    "summary": f"[HITL Approved] {d_res.message}",
                    "goal": str(payload.get("goal") or ""),
                    "window_title": d_res.window_title,
                    "step_timeline": list(getattr(d_res, "step_timeline", []) or []),
                    "suggestions": list(getattr(d_res, "suggestions", []) or []),
                    "latency_ms": d_res.total_ms,
                    "token_used": 0,
                    "audit_sha256": d_res.audit_sha256,
                },
            )
        else:
            bundle = _api().LEDGER.append(
                AuditBundle(
                    run_id=rec.run_id,
                    idempotency_key=rec.idempotency_key,
                    tool_name=rec.tool_name,
                    tier_used="Tier0_PolicyGate",
                    twin_verified=True,
                    reconciliation_rate=1.0,
                    approver_signature=rec.approver_signature or f"rejected:{req.approver_id}",
                )
            )
            void_result = {"status": "REJECTED_BLOCKED", "audit_sha256": bundle.bundle_sha256}
    elif req.auto_execute and payload.get("idempotency_key") and (payload.get("vendor") or payload.get("extra_payload")):
        if rec.status == "APPROVED":
            saved_faults = _api()._INTERRUPT_FAULTS.pop(interrupt_id, None)
            saved_profile = _api()._INTERRUPT_PROFILES.pop(interrupt_id, str(payload.get("profile_id") or "dolibarr-erp-sync"))
            trig = MCPTriggerRequest(
                tool_name=rec.tool_name or "erp.create_voucher",
                profile_id=saved_profile,
                idempotency_key=str(payload["idempotency_key"]),
                vendor=str(payload.get("vendor") or "CustomWebEntry"),
                amount=float(payload.get("amount", 1.0)) if float(payload.get("amount", 1.0)) > 0 else 1.0,
                tax_id=str(payload.get("tax_id", "91330100MA2800001X")),
                approved_interrupt_id=interrupt_id,
                faults=saved_faults,
                payload=dict(payload.get("extra_payload") or {}),
            )
            exec_result = await svc._run_trigger_via_engine(trig)
        else:
            void_res: Dict[str, Any] = {}
            audit_sha = ""
            try:
                engine = svc._build_workflow_engine()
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
                bundle = _api().LEDGER.append(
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

    await _api().EVENT_BUS.publish(
        "interrupt_resumed",
        {
            "interrupt_id": rec.interrupt_id,
            "idempotency_key": rec.idempotency_key,
            "status": rec.status,
            "approver_id": req.approver_id,
            "approver_role": approver_role,
            "approver_signature": rec.approver_signature,
            "execution_result": exec_result,
            "void_result": void_result,
            "role": "guardian",
            "role_status": "COMPLETED" if rec.status == "APPROVED" else "REJECTED",
        },
    )
    return {"item": rec.model_dump(), "execution_result": exec_result, "void_result": void_result}


