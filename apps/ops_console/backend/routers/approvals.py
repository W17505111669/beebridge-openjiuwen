"""HITL 审批列表与 Maker-Checker 续跑路由。"""
from __future__ import annotations

import asyncio
from functools import partial
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException
import redis.exceptions

from apps.ops_console.backend import write_registry
from apps.ops_console.backend import execution_service as svc
from apps.ops_console.backend.api import (
    MCPTriggerRequest,
    ResumeRequest,
    require_console_auth,
    require_approver_auth,
    require_demo_or_console_auth,
)
from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
from packages.openjiuwen_legacy_mcp import operation_store
from packages.openjiuwen_legacy_mcp.operation_store import StoreUnavailable
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle

logger = logging.getLogger(__name__)
router = APIRouter(tags=["approvals"])


def _api() -> Any:
    from apps.ops_console.backend import api as ops_api

    return ops_api


def actionable_approvals(items: list) -> dict:
    """Decision records survive a worker exit. Never present a claimed item as actionable."""
    db = _api().RUNTIME_DIR / "web_requests.db"
    pending, review = [], []
    if not items:
        return {"items": [], "review_required": []}
    try:
        bindings = operation_store.pending_bindings(db)
    except StoreUnavailable:
        bindings = None
    for rec in items:
        if (rec.tool_name == "erp.create_order" or rec.payload.get("workflow_plan")) and _api()._is_public_demo_mode():
            continue
        row = (bindings or {}).get(rec.interrupt_id)
        if bindings is None:
            reason = "STORE_UNAVAILABLE"
        elif not row or row["root_run_id"] != rec.run_id or not rec.has_scope():
            reason = "MISSING_BINDING"
        elif row["decision_claimed"]:
            reason = "DECISION_CLAIMED"
        elif _api().CHECKPOINTER.pending_matches(rec, row):
            reason = ""
        else:
            reason = "MISSING_BINDING"
        if reason:
            review.append({"interrupt_id": rec.interrupt_id, "run_id": rec.run_id, "reason_code": reason})
        else:
            item = rec.model_dump()
            if rec.tool_name == "erp.create_order":
                from apps.ops_console.backend.routers.order_batches import service

                try:
                    state = service().approval_state(rec)
                except StoreUnavailable:
                    state = "INACTIVE"
                if state == "INACTIVE":
                    continue
                if state == "RECOVER_FIRST":
                    item["requires_batch_recovery"] = True
            pending.append(item)
    return {"items": pending, "review_required": review}


@router.get("/api/approvals", dependencies=[Depends(require_demo_or_console_auth)])
async def list_approvals() -> Dict[str, Any]:
    try:
        items = await _api().CHECKPOINTER.alist_pending()
        return {**await asyncio.to_thread(actionable_approvals, items), "checkpointer_available": True}
    except (redis.exceptions.RedisError, OSError, RuntimeError, TimeoutError) as exc:
        logger.warning("GET /api/approvals checkpointer offline fallback: %s", exc)
        try:
            fallback_items = await asyncio.to_thread(_api().CHECKPOINTER.list_pending)
        except Exception as fallback_exc:
            logger.warning("GET /api/approvals local fallback failed: %s", fallback_exc)
            fallback_items = []
        return {
            **await asyncio.to_thread(actionable_approvals, fallback_items),
            "checkpointer_available": False,
            "warning": f"Checkpointer offline fallback active: {exc}",
        }



def reject_state(payload: dict) -> str:
    return "REJECTED_BLOCKED" if payload.get("write_phase") == "PRE_SUBMIT" else "REVIEW_REQUIRED"


async def _resume_desktop(rec: Any, payload: dict) -> dict:
    from apps.ops_console.backend.routers.desktop import configure_desktop_threshold
    from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent
    from packages.openjiuwen_legacy_mcp.desktop_outcome import business_id

    agent = DesktopAutoAgent(skills_root=_api().SKILLS_ROOT, audit_ledger=_api().LEDGER)
    await configure_desktop_threshold(agent)
    agent.approval = (_api().CHECKPOINTER, rec)
    agent.standalone_steps = rec.payload.get("standalone_steps") is True
    agent.auto_save = rec.payload.get("auto_save") is True
    agent.save_with_receipt = rec.payload.get("save_with_receipt") is True
    agent.dismiss_save_notice = agent.auto_save and rec.payload.get("dismiss_save_notice") is True
    # Never infer a new plan or grant new remote consent when resuming a signed request.
    agent.desktop_model = None
    agent.plan_context = rec.payload.get("workflow_plan")
    agent.excel_row = rec.payload.get("desktop_excel_row")
    from packages.swarm_agents.runtime import Run
    from uuid import uuid4

    execution = Run(_api().RUNTIME_DIR / "web_requests.db", f"dauto_{uuid4().hex[:8]}",
                    rec.run_id, rec.interrupt_id)
    agent.execution = execution
    await _api().EVENT_BUS.publish("run_started", {
        "run_id": execution.run_id, "root_run_id": rec.run_id, "action_id": execution.action_id,
        "app_type": "desktop", "profile_id": payload["profile_id"], "role": "guardian",
        "role_status": "RUNNING", "interrupt_id": rec.interrupt_id,
    })
    d_res = await agent.auto_run(
        title_regex=str(payload.get("title_regex") or ""),
        profile_id=str(payload.get("profile_id") or ""),
        goal=str(payload.get("goal") or ""),
        params=dict(payload.get("params") or {}),
        approved=True,
        dry_run_dialog_cancel=bool(payload.get("dry_run_dialog_cancel", False)),
    )
    exec_result = d_res.to_dict()
    exec_result.pop("approval_context", None)
    exec_result.update(idempotency_key=f"DSK-{d_res.run_id}",
                       save_verified=d_res.status in {"COMPLETED","SAVED"},
                       business_id=exec_result.get("business_id") or payload.get("business_id") or business_id(payload.get("params") or {}))
    exec_result.update(root_run_id=rec.run_id, interrupt_id=rec.interrupt_id, decision="APPROVED")
    await asyncio.to_thread(
        svc.append_run_history,
        {
            "run_id": d_res.run_id,
            "root_run_id": rec.run_id,
            **({"workflow_plan":agent.plan_context} if agent.plan_context else {}),
            "decision": "APPROVED",
            "resumed_from": rec.interrupt_id,
            "interrupt_id": rec.interrupt_id,
            "profile_id": d_res.profile_id,
            "app_type": "desktop",
            "idempotency_key": exec_result["idempotency_key"],
            "business_id": exec_result["business_id"],
            "save_verified": exec_result["save_verified"],
            "button_clicked": exec_result.get("button_clicked", ""),
            "menu_command_executed": exec_result.get("menu_command_executed", ""),
            "fields_updated": exec_result.get("fields_updated", {}),
            "field_observations": exec_result.get("field_observations", []),
            "save_attempted": exec_result.get("save_attempted",False),
            "review_action_id": exec_result.get("review_action_id",""),
            "review_unread": exec_result.get("review_unread",[]),
            "status": d_res.status,
            "summary": f"[HITL Approved] {d_res.message}",
            "goal": str(payload.get("goal") or ""),
            "window_title": d_res.window_title,
            "readback_verified": d_res.readback_verified,
            "step_timeline": list(getattr(d_res, "step_timeline", []) or []),
            "suggestions": list(getattr(d_res, "suggestions", []) or []),
            "latency_ms": d_res.total_ms,
            "token_used": 0,
            "audit_sha256": d_res.audit_sha256,
            **svc.audit_fields(exec_result),
        },
    )
    return exec_result


async def _resume_web(rec: Any, payload: dict, profile: str, faults: Any) -> dict:
    if rec.idempotency_key != payload.get("idempotency_key") or not payload.get("vendor"):
        raise HTTPException(409, detail={"error_code": "APPROVAL_MISMATCH", "message": "请核实审批任务的业务信息"})
    amount = {} if payload.get("amount") is None else {"amount": payload["amount"]}
    trig = MCPTriggerRequest(
        tool_name=rec.tool_name,
        profile_id=profile,
        idempotency_key=rec.idempotency_key,
        vendor=payload["vendor"],
        **({"tax_id": payload["tax_id"]} if "tax_id" in payload else {}),
        approved_interrupt_id=rec.interrupt_id,
        sync_treasury=payload.get("sync_treasury", True),
        faults=payload.get("faults", faults),
        payload=dict(payload.get("extra_payload") or {}),
        **amount,
    )
    return await svc._run_trigger_via_engine(trig, root_run_id=rec.run_id)


@router.post("/api/approvals/{interrupt_id}/resume")
async def resume_approval(
    interrupt_id: str,
    req: ResumeRequest,
    approver_role: str = Depends(require_approver_auth),
) -> Dict[str, Any]:
    if not req.approver_id.strip():
        raise HTTPException(422, detail={"error_code": "APPROVER_REQUIRED", "message": "审批人不能为空"})
    _api().EVENT_BUS.bind_loop()
    db = _api().RUNTIME_DIR / "web_requests.db"
    try:
        pending = await _api().CHECKPOINTER.aget(interrupt_id)
        if (pending.tool_name == "erp.create_order" or pending.payload.get("workflow_plan")) and approver_role == "public_demo_approver":
            raise HTTPException(403, "演示用户不能审批订单批次或已发布流程")
        if pending.status == "EXPIRED":
            raise TimeoutError(f"Interrupt {interrupt_id} has expired at {pending.expires_at}")
        if pending.status != "PENDING":
            raise HTTPException(409, detail={"error_code": "ALREADY_DECIDED", "message": interrupt_id})
        if req.decision == "APPROVE" and not pending.has_scope():
            raise HTTPException(409, detail={"error_code": "REVIEW_REQUIRED", "message": "审批证据缺失或已更改，请人工复核"})
        if req.decision == "APPROVE" and req.auto_execute and pending.payload.get("needs_input"):
            raise HTTPException(422, detail={"error_code": "INPUT_REQUIRED",
                                            "message": "此审批含已脱敏凭据或文件，请重新提供后发起新任务"})
        # Claim the decision before mutating the checkpoint, across threads and processes.
        scope = "decision:" + pending.run_id
        snapshot = pending.payload
        order = ((snapshot["profile_id"], pending.idempotency_key, snapshot["order_digest"])
                 if snapshot.get("order_digest") else None)
        key = tuple((snapshot.get("intent") or {}).get("identity") or ())
        if snapshot.get("app_type") == "desktop" and snapshot.get("continuation") and len(key) == 4:
            key = (*key[:2], "EXECUTE_AFTER_" + snapshot["continuation"], key[3])
        claim = partial(write_registry.claim, db, scope, interrupt_id, {}, pending_order=order,
                        reservation=key if not order and len(key) == 4 else None)
        if pending.tool_name == "erp.create_order":
            from apps.ops_console.backend.routers.order_batches import service

            flag, _ = await asyncio.to_thread(service().claim_decision, pending, claim)
        else:
            flag, _ = await asyncio.to_thread(claim)
        if flag == "NOT_READY":
            raise HTTPException(409, detail={"error_code": "APPROVAL_NOT_READY", "message": "请刷新待办后再决定"})
        if (flag == "BUSY" and req.decision == "REJECT" and approver_role != "public_demo_approver"
                and snapshot.get("write_phase") == "PRE_SUBMIT" and pending.has_scope()
                and await asyncio.to_thread(operation_store.take_over_rejection, db, pending.run_id,
                                            interrupt_id, req.comment)):
            flag = "NEW"
        if flag != "NEW":
            raise HTTPException(409, detail={"error_code": "ALREADY_DECIDED", "message": interrupt_id})
        rec = await _api().CHECKPOINTER.aresume_from_interrupt(
            interrupt_id, req.decision, req.approver_id, req.comment, approver_role=approver_role,
            execute=req.auto_execute,
        )
        status = "APPROVED_NOT_EXECUTED" if rec.status == "APPROVED" and not req.auto_execute else rec.status
        await asyncio.to_thread(write_registry.finish, db, scope, interrupt_id, {"status": status})
    except StoreUnavailable as exc:
        raise HTTPException(503, detail={"error_code": "STORE_UNAVAILABLE", "message": "写入登记不可用，请核查"}) from exc
    except ValueError as exc:
        raise HTTPException(409, detail={"error_code": "REVIEW_REQUIRED", "message": "审批信息无效，请人工复核"}) from exc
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
    if rec.tool_name == "erp.create_order":
        from apps.ops_console.backend.routers.order_batches import service, translate_errors

        with translate_errors():
            result = await asyncio.to_thread(service().decision, rec)
        await asyncio.to_thread(svc.append_run_history, {
            **result, "app_type": "order_batch", "profile_id": payload["profile_id"],
            "root_run_id": rec.run_id, "idempotency_key": rec.idempotency_key, "decision": rec.status,
        })
        # The bus projects Guardian from the approval status. Only a sealed order
        # readback establishes LEDGER evidence, independently of that decision.
        verified = result["status"] == "VERIFIED" and result.get("evidence_ref")
        await _api().EVENT_BUS.publish("interrupt_resumed", {
            **result, "app_type": "order_batch", "profile_id": payload["profile_id"],
            "root_run_id": rec.run_id, "role": "guardian",
            "role_status": "COMPLETED" if rec.status == "APPROVED" else "REJECTED",
            "status": rec.status, "decision": rec.status, "outcome": result["status"],
            "evidence_level": "LEDGER" if verified else result.get("evidence_level", "NONE"),
        })
        return {"item": rec.model_dump(), "status": result["status"],
                "execution_result": result if rec.execute_approved else None, "void_result": None}
    profile = str(payload.get("profile_id") or "dolibarr-erp-sync")
    desktop = payload.get("app_type") == "desktop"
    booking = await asyncio.to_thread(operation_store.inspect_operation, db, key) if len(key) == 4 else None
    if booking and (booking["root_run_id"] != rec.run_id or booking["interrupt_id"] != interrupt_id):
        booking = None
    saved_faults = _api()._INTERRUPT_FAULTS.pop(interrupt_id, None)
    _api()._INTERRUPT_PROFILES.pop(interrupt_id, None)
    final = {
        "run_id": rec.run_id, "root_run_id": rec.run_id, "profile_id": profile,
        "app_type": "desktop" if desktop else "web", "interrupt_id": rec.interrupt_id,
        "idempotency_key": rec.idempotency_key, "decision": rec.status, "amount": payload.get("amount"),
        "vendor": payload.get("vendor", ""), "tax_id": payload.get("tax_id", ""),
        "latency_ms": 0.0, "token_used": 0, "audit_sha256": "",
    }
    if booking:
        final.update(action_id=booking["action_id"], approval_id=interrupt_id)
    if desktop:
        final["business_id"] = payload.get("business_id", "")
        final["save_verified"] = False
    try:
        if rec.status == "REJECTED" or not req.auto_execute:
            state = reject_state(payload) if rec.status == "REJECTED" else "APPROVED_NOT_EXECUTED"
            facts = evidence(rec.run_id, profile, state, app_type=final["app_type"])
            if booking:
                facts["action_id"] = booking["action_id"]
            bundle = _api().LEDGER.seal(AuditBundle(
                run_id=rec.run_id, idempotency_key=rec.idempotency_key, tool_name=rec.tool_name,
                tier_used="Tier0_PolicyGate", twin_verified=False, reconciliation_rate=None,
                outcome=state, approver_signature=rec.approver_signature,
                evidence_v2=facts,
            ))
            final.update(status=state, **projection(bundle), summary=state)
            if rec.status == "REJECTED":
                void_result = {"status": state, "attempted": False, "void": {}, **projection(bundle)}
            await asyncio.to_thread(svc.append_run_history, final)
        else:
            if desktop:
                exec_result = await _resume_desktop(rec, payload)
            else:
                exec_result = await _resume_web(rec, payload, profile, saved_faults)
            final.update(exec_result)
    except Exception as exc:
        # Approval already committed. A failed resume must supersede the pending history.
        final.update(status="UNVERIFIED", summary="审批已记录，执行结果待核实")
        if isinstance(exc, HTTPException) and exc.status_code in (404, 409):
            final.update(status="FAILED", summary="审批已记录，无法按原任务执行")
        await asyncio.to_thread(svc.append_run_history, final)
        raise
    finally:
        if booking and not payload.get("order_digest"):
            # A denial or failed approval must supersede the pending reservation, never a resumed action.
            current = await asyncio.to_thread(operation_store.inspect_operation, db, key)
            if current and current["state"] == "PENDING_APPROVAL" and current["action_id"] == booking["action_id"]:
                await asyncio.to_thread(operation_store.close_unsent, db, key, booking["action_id"],
                                        {"status": final["status"]}, interrupt_id=interrupt_id)
        if not desktop and payload.get("order_digest"):
            try:
                await asyncio.to_thread(write_registry.close_pending, db, profile, rec.idempotency_key, final)
            except StoreUnavailable as exc:
                raise HTTPException(503, detail={"error_code": "STORE_UNAVAILABLE", "message": "审批结果待核查"}) from exc

    await _api().EVENT_BUS.publish(
        "interrupt_resumed",
        {
            "profile_id": profile, "app_type": payload.get("app_type", "web"),
            "run_id": final["run_id"],
            "root_run_id": rec.run_id,
            "action_id": final.get("action_id", ""),
            "interrupt_id": rec.interrupt_id,
            "idempotency_key": final["idempotency_key"] if desktop else rec.idempotency_key,
            **({"business_id": final["business_id"], "save_verified": final["save_verified"]} if desktop else {}),
            "status": rec.status,
            "outcome": final["status"],
            "approver_id": req.approver_id,
            "approver_role": approver_role,
            "approver_signature": rec.approver_signature,
            "execution_result": exec_result,
            "void_result": void_result,
            "role": "guardian",
            "role_status": "COMPLETED" if rec.status == "APPROVED" else "REJECTED",
        },
    )
    if desktop and exec_result is not None:
        from apps.ops_console.backend.routers.desktop import publish_desktop_result

        await publish_desktop_result(exec_result, exec_result["idempotency_key"], resumed=True)
    return {"item": rec.model_dump(), "status": final["status"], "execution_result": exec_result, "void_result": void_result}


def _recovery(action_id, reason=None):
    try:
        return operation_store.recovery(_api().RUNTIME_DIR / "web_requests.db", action_id, reason=reason)
    except KeyError as exc:
        raise HTTPException(404, "Unknown action") from exc
    except operation_store.HandoverDenied as exc:
        raise HTTPException(409, "不能证明尚未发送，禁止重投") from exc
    except StoreUnavailable as exc:
        raise HTTPException(503, "当前登记不可用") from exc


@router.get("/api/operations/{action_id}/recovery", dependencies=[Depends(require_console_auth)])
def inspect_recovery(action_id: str):
    return _recovery(action_id)


@router.post("/api/operations/{action_id}/recovery")
def confirm_unsent(action_id: str, reason: str = Body(embed=True, max_length=240),
                   role: str = Depends(require_approver_auth)):
    if role == "public_demo_approver":
        raise HTTPException(403, "Demo cannot take over an operation")
    if not reason.strip():
        raise HTTPException(422, "需要接管原因")
    return _recovery(action_id, reason)
