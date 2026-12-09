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
    if req.auto_execute and payload.get("idempotency_key") and payload.get("vendor"):
        if rec.status == "APPROVED":
            saved_faults = _api()._INTERRUPT_FAULTS.pop(interrupt_id, None)
            saved_profile = _api()._INTERRUPT_PROFILES.pop(interrupt_id, str(payload.get("profile_id") or "dolibarr-erp-sync"))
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


