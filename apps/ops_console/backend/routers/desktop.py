"""Windows 原生桌面老软件窗口枚举、自动发现、快照预览与零配置执行 HTTP REST 路由。"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
from typing import Any, Dict, Tuple
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from packages.swarm_agents.runtime import Run
from apps.ops_console.backend import execution_service as svc
from apps.ops_console.backend.api import (
    require_console_auth,
    require_demo_or_console_auth,
)
from packages.openjiuwen_legacy_mcp.ai_discovery_enhancer import enhance_desktop_profile_with_vlm
from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    available_desktop_profiles,
    capture_desktop_window_preview,
    ensure_windows_dpi_awareness,
    list_visible_desktop_windows,
)
from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent
from packages.openjiuwen_legacy_mcp import desktop_flow, desktop_target, desktop_session
from packages.openjiuwen_legacy_mcp.desktop_adapter import Win32DesktopBackend
from packages.openjiuwen_legacy_mcp.desktop_outcome import business_id
from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile
from packages.openjiuwen_legacy_mcp.user_settings import load_user_settings
from packages.twin_sandbox.profiles import (
    delete_desktop_profile,
    generate_desktop_mcp_tool_schema,
    list_desktop_profiles,
    register_desktop_profile,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["desktop"])


def _api() -> Any:
    from apps.ops_console.backend import api as ops_api

    return ops_api


def _classify_desktop_exception(exc: Exception, *, default_code: str) -> Tuple[int, str]:
    if isinstance(exc,desktop_target.WindowRefused) and exc.status=="APP_STARTUP_BLOCKED":
        return 409,exc.status
    if isinstance(exc, LookupError):
        return 404, "WINDOW_NOT_FOUND"
    if isinstance(exc, (re.error, ValueError)):
        return 422, "INVALID_DESKTOP_REQUEST"
    if isinstance(exc, RuntimeError):
        msg_low = str(exc).lower()
        if "only supported on windows" in msg_low:
            return 501, "DESKTOP_UNSUPPORTED"
        if "minimized" in msg_low:
            return 422, "WINDOW_MINIMIZED"
        return 502, default_code
    return 502, default_code


class DesktopDiscoverRequest(BaseModel):
    title_regex: str
    profile_id: str = ""
    executable_name: str = ""
    save_profile: bool = False
    capture_preview: bool = True
    enable_ai_enhance: bool = True


class DesktopSnapshotRequest(BaseModel):
    title_regex: str
    profile_id: str = "desktop-preview"


class DesktopProfileSaveRequest(BaseModel):
    profile: Dict[str, Any]


class DesktopAutoRunRequest(BaseModel):
    title_regex: str
    profile_id: str = ""
    goal: str = ""
    params: Dict[str, Any] = Field(default_factory=dict)
    approved: bool = False
    dry_run_dialog_cancel: bool = False
    save_profile: bool = False


class WorkflowRequest(BaseModel):
    title_regex: str = Field(min_length=1)
    profile_id: str = ""
    steps: list[desktop_flow.Step] = Field(min_length=1, max_length=12)
    dry_run_dialog_cancel: bool = False


@router.post("/api/desktop/workflow", dependencies=[Depends(require_console_auth)])
async def desktop_workflow(req: WorkflowRequest) -> Dict[str, Any]:
    """Only progress after observed navigation. Never auto-resume an approval or retry a save."""
    return await execute_workflow(req)


async def execute_workflow(req: WorkflowRequest, *, monitor=None) -> Dict[str, Any]:
    """The legacy endpoint and published plans share the lease, route and Runner."""
    try:
        steps = desktop_flow.parse_steps(req.steps)
    except ValueError as exc:
        raise HTTPException(422,detail={"error_code":"INVALID_STEPS","message":str(exc)}) from exc
    await svc.ensure_operation_store()
    reports = []
    result = {}
    reference = ""
    try:
        with desktop_session.exclusive(_api().RUNTIME_DIR, workflow=True):
            target = desktop_target.WindowLease.capture(Win32DesktopBackend(), req.title_regex)
            route = desktop_flow.Route(target)
            for index, step in enumerate(steps):
                if monitor:
                    await monitor.before(index, route, step, result)
                if index:
                    route.advance(step, result)
                target = route.target(step)
                if monitor:
                    monitor.check(index, target, step)
                params = {step.page+"::"+k if step.page else k:v for k,v in step.params.items()}
                token = desktop_flow.bound_step.set((target,step.page))
                plan = desktop_flow.bound_plan.set(monitor.reference(index) if monitor else None)
                try:
                    result = await _run_desktop(DesktopAutoRunRequest(
                        title_regex="^"+re.escape(target.title)+"$",profile_id=req.profile_id,
                        goal=step.goal,params=params,dry_run_dialog_cancel=req.dry_run_dialog_cancel),
                        continuation=result.get("action_id", ""), previous=reference,
                        workflow_root=result.get("root_run_id", ""))
                finally:
                    desktop_flow.bound_plan.reset(plan)
                    desktop_flow.bound_step.reset(token)
                reference = result.get("business_id") or reference
                advance = not monitor or req.dry_run_dialog_cancel or monitor.may_advance(index,result)
                report = {k: result.get(k) for k in ("status","message","run_id","window_title","business_id",
                          "action_id","root_run_id","evidence_level","active_page","next_window","save_verified","interrupt_id","audit_sha256","field_observations")}
                reports.append(dict(report,step=index+1,goal=step.goal))
                if monitor:
                    reports[-1]["plan_node"] = monitor.steps[index]["node"]
                if req.dry_run_dialog_cancel:
                    result["message"] = "已检查步骤结构和首窗。演练不会翻页或打开子窗，后续窗口将在实际执行时核验。"
                    break
                if not advance:
                    break
                if result["status"] not in {"WINDOW_OPENED","BACKFILLED","NAVIGATED","AWAITING_CONFIRMATION"}:
                    break
    except desktop_target.WindowRefused as exc:
        result={"status":exc.status,"message":str(exc),"save_verified":False,"suggestions":list(exc.titles)}
    result["workflow_steps"] = reports
    result["workflow_total"] = len(steps)
    result["business_id"] = result.get("business_id") or reference
    return result


@router.get("/api/desktop/profiles", dependencies=[Depends(require_demo_or_console_auth)])
async def list_desktop_profiles_api() -> Dict[str, Any]:
    extra_dir = _api().get_desktop_profiles_dir()
    profiles = await asyncio.to_thread(list_desktop_profiles, extra_dir)
    raw_list = await asyncio.to_thread(available_desktop_profiles, extra_dir)
    mcp_tools = [generate_desktop_mcp_tool_schema(p) for p in profiles]
    return {
        "count": len(raw_list),
        "platform": sys.platform,
        "desktop_supported": sys.platform == "win32",
        "profiles": raw_list,
        "mcp_tools": mcp_tools,
    }


@router.get("/api/desktop/windows", dependencies=[Depends(require_console_auth)])
async def list_desktop_windows_api() -> Dict[str, Any]:
    """枚举当前本机桌面可见顶层窗口，供前端接入向导一步勾选。"""
    windows = await asyncio.to_thread(list_visible_desktop_windows)
    return {
        "platform": sys.platform,
        "desktop_supported": sys.platform == "win32",
        "count": len(windows),
        "windows": windows,
    }


@router.post("/api/desktop/discover", dependencies=[Depends(require_console_auth)])
async def discover_desktop_app_api(req: DesktopDiscoverRequest) -> Dict[str, Any]:
    persist_dir = _api().get_desktop_profiles_dir()
    try:
        agent = DesktopAutoAgent(skills_root=_api().SKILLS_ROOT, audit_ledger=_api().LEDGER)
        prof, ctrl_count, disc_ms = await asyncio.to_thread(
            agent.auto_discover,
            req.title_regex,
            profile_id=req.profile_id.strip(),
            executable_name=req.executable_name.strip(),
            save_profile=req.save_profile,
            profiles_dir=persist_dir,
        )
    except HTTPException:
        raise
    except Exception as exc:
        status_code, err_code = _classify_desktop_exception(exc, default_code="DESKTOP_DISCOVER_ERROR")
        if status_code >= 500:
            logger.exception("Desktop discover failed for regex=%r", req.title_regex)
        raise HTTPException(
            status_code=status_code,
            detail={"error_code": err_code, "message": str(exc)},
        ) from exc

    preview: Dict[str, Any] = {}
    if req.capture_preview:
        try:
            preview = await asyncio.to_thread(
                capture_desktop_window_preview,
                req.title_regex,
                profile_id=prof.profile_id,
            )
        except Exception as exc:
            logger.warning("Desktop discover preview capture failed: %s", exc)

    if req.enable_ai_enhance:
        try:
            prof, _enhance_meta = await enhance_desktop_profile_with_vlm(
                prof,
                str(preview.get("som_screenshot_b64") or ""),
                str(preview.get("screenshot_b64") or ""),
                runtime_dir=_api().RUNTIME_DIR,
                vault=_api().get_profile_vault(),
            )
        except Exception as exc:
            logger.warning("Desktop profile VLM enhancement failed (continuing with heuristic draft): %s", exc)

    if preview.get("screenshot_b64") or preview.get("som_screenshot_b64"):
        _api().EVENT_BUS.set_profile_screenshots(
            prof.profile_id,
            prod_b64=str(preview.get("screenshot_b64") or ""),
            som_b64=str(preview.get("som_screenshot_b64") or ""),
            runtime_dir=_api().RUNTIME_DIR,
        )

    if req.save_profile:
        try:
            await asyncio.to_thread(register_desktop_profile, prof, persist_dir=persist_dir)
        except HTTPException:
            raise
        except Exception as exc:
            status_code, err_code = _classify_desktop_exception(exc, default_code="DESKTOP_PROFILE_SAVE_ERROR")
            logger.exception("Desktop profile persistence failed for profile_id=%r", prof.profile_id)
            raise HTTPException(
                status_code=status_code,
                detail={"error_code": err_code, "message": str(exc)},
            ) from exc

    return {
        "status": "DISCOVERED",
        "controls_discovered": ctrl_count,
        "menus_discovered": len(prof.menu_commands),
        "discovery_ms": disc_ms,
        "profile": prof.model_dump(),
        "mcp_tool_schema": generate_desktop_mcp_tool_schema(prof),
        "controls": preview.get("controls", []),
        "screenshot_b64": preview.get("screenshot_b64", ""),
        "som_screenshot_b64": preview.get("som_screenshot_b64", ""),
        "som_marks_count": preview.get("som_marks_count", 0),
        "uia_controls_count": preview.get("uia_controls_count", 0),
        "window_rect": preview.get("window_rect", []),
        "image_size": preview.get("image_size", []),
        "dpi_scale": preview.get("dpi_scale", ensure_windows_dpi_awareness()),
        "ai_enhancement": prof.ai_enhancement,
        "disabled_controls_skipped": prof.disabled_controls_skipped,
    }


@router.post("/api/desktop/snapshot", dependencies=[Depends(require_console_auth)])
async def snapshot_desktop_window_api(req: DesktopSnapshotRequest) -> Dict[str, Any]:
    """只读抓拍桌面窗口实时画面与 SoM 红框标注图（0 真实点击）。"""
    try:
        preview = await asyncio.to_thread(
            capture_desktop_window_preview,
            req.title_regex,
            profile_id=req.profile_id or "desktop-preview",
        )
    except HTTPException:
        raise
    except Exception as exc:
        status_code, err_code = _classify_desktop_exception(exc, default_code="DESKTOP_SNAPSHOT_ERROR")
        if status_code >= 500:
            logger.exception("Desktop snapshot failed for regex=%r", req.title_regex)
        raise HTTPException(
            status_code=status_code,
            detail={"error_code": err_code, "message": str(exc)},
        ) from exc
    eff_profile = req.profile_id.strip() or "desktop-preview"
    prod_shot = str(preview.get("screenshot_b64") or "")
    som_shot = str(preview.get("som_screenshot_b64") or "")
    if prod_shot or som_shot:
        _api().EVENT_BUS.set_profile_screenshots(
            eff_profile,
            prod_b64=prod_shot,
            som_b64=som_shot,
            runtime_dir=_api().RUNTIME_DIR,
        )
    await _api().EVENT_BUS.publish(
        "desktop_snapshot_ready",
        {
            "app_type": "desktop",
            "profile_id": eff_profile,
            "screenshot_b64": prod_shot,
            "som_screenshot_b64": som_shot,
            "som_marks_count": int(preview.get("som_marks_count") or 0),
        },
    )
    return {
        "status": "CAPTURED",
        "image_size": preview.get("image_size", []),
        "dpi_scale": preview.get("dpi_scale", ensure_windows_dpi_awareness()),
        **preview,
    }


@router.post("/api/desktop/profiles/save", dependencies=[Depends(require_console_auth)])
async def save_desktop_profile_api(req: DesktopProfileSaveRequest) -> Dict[str, Any]:
    try:
        prof = DesktopAppProfile.model_validate(req.profile)
    except Exception as exc:
        raise HTTPException(status_code=422, detail={"error_code": "INVALID_DESKTOP_PROFILE", "message": str(exc)}) from exc
    saved = await asyncio.to_thread(
        register_desktop_profile,
        prof,
        persist_dir=_api().get_desktop_profiles_dir(),
    )
    schema = generate_desktop_mcp_tool_schema(saved)
    await _api().EVENT_BUS.publish(
        "desktop_profile_saved",
        {"profile_id": saved.profile_id, "display_name": saved.display_name, "mcp_tool_schema": schema},
    )
    return {"status": "SAVED", "profile": saved.model_dump(), "mcp_tool_schema": schema}


@router.delete("/api/desktop/profiles/{profile_id}", dependencies=[Depends(require_console_auth)])
async def delete_desktop_profile_api(profile_id: str) -> Dict[str, Any]:
    try:
        removed = await asyncio.to_thread(
            delete_desktop_profile,
            profile_id,
            persist_dir=_api().get_desktop_profiles_dir(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "BUILTIN_PROTECTED", "message": str(exc)}) from exc
    if not removed:
        raise HTTPException(status_code=404, detail={"error_code": "PROFILE_NOT_FOUND", "message": f"Unknown desktop profile: {profile_id}"})
    return {"status": "DELETED", "profile_id": profile_id}


async def configure_desktop_threshold(agent: Any) -> None:
    if hasattr(agent, "profiles_dir"):
        agent.profiles_dir = _api().get_desktop_profiles_dir()
    if hasattr(agent, "high_amount_threshold"):
        agent.high_amount_threshold = (await asyncio.to_thread(load_user_settings, _api().RUNTIME_DIR)).high_amount_threshold


@router.post("/api/desktop/auto-run", dependencies=[Depends(require_console_auth)])
async def auto_run_desktop_app_api(req: DesktopAutoRunRequest) -> Dict[str, Any]:
    return await _run_desktop(req)


async def _run_desktop(req: DesktopAutoRunRequest, *, continuation: str = "", previous: str = "",
                       workflow_root: str = "") -> Dict[str, Any]:
    await svc.ensure_operation_store()
    _api().EVENT_BUS.bind_loop()
    eff_profile = req.profile_id.strip() or "desktop-auto"
    reference = business_id(req.params)
    execution = Run(_api().RUNTIME_DIR / "web_requests.db", f"dauto_{uuid4().hex[:8]}", workflow_root)
    metadata = {"run_id": execution.run_id, "root_run_id": execution.root_run_id, "action_id": execution.action_id}
    await _api().EVENT_BUS.publish(
        "run_started",
        {
            **metadata, "app_type": "desktop",
            "profile_id": eff_profile,
            "business_id": reference,
            "vendor": req.goal or req.title_regex,
            "amount": 0,
            "role": "leader",
            "role_status": "RUNNING",
        },
    )
    try:
        agent = DesktopAutoAgent(skills_root=_api().SKILLS_ROOT, audit_ledger=_api().LEDGER)
        agent.execution = execution
        agent.checkpointer = _api().CHECKPOINTER
        agent.workflow_root = workflow_root
        agent.continuation = continuation
        agent.continuation_document = previous
        agent.standalone_steps = desktop_flow.bound_step.get() is None
        agent.plan_context = desktop_flow.bound_plan.get()
        await configure_desktop_threshold(agent)
        res = await agent.auto_run(
            title_regex=req.title_regex,
            profile_id=req.profile_id.strip(),
            goal=req.goal,
            params=req.params,
            approved=req.approved,
            dry_run_dialog_cancel=req.dry_run_dialog_cancel,
            save_profile=req.save_profile,
        )
    except HTTPException:
        raise
    except Exception as exc:
        status_code, err_code = _classify_desktop_exception(exc, default_code="DESKTOP_EXECUTION_ERROR")
        if status_code >= 500:
            logger.exception("Desktop auto-run failed for regex=%r", req.title_regex)
        await _api().EVENT_BUS.publish(
            "run_failed",
            {
                **metadata, "profile_id": eff_profile, "app_type": "desktop",
                "error_code": err_code,
                "error": str(exc),
                "role": "runner",
                "role_status": "FAILED",
            },
        )
        raise HTTPException(
            status_code=status_code,
            detail={"error_code": err_code, "message": str(exc)},
        ) from exc

    out = res.to_dict()
    if desktop_flow.bound_plan.get():
        out["workflow_plan"] = desktop_flow.bound_plan.get()
    metadata.update(root_run_id=out.get("root_run_id") or execution.root_run_id,
                    action_id=out.get("action_id") or execution.action_id)
    reference = out.get("business_id") or reference
    pending_context = out.pop("approval_context", {})
    out.update(business_id=reference, idempotency_key=f"DSK-{res.run_id}", save_verified=res.status == "COMPLETED")
    step_timeline = list(getattr(res, "step_timeline", []) or [])
    suggestions = list(getattr(res, "suggestions", []) or [])
    if out.get("snapshot_b64") or out.get("som_screenshot_b64"):
        _api().EVENT_BUS.set_profile_screenshots(
            "desktop:" + (res.profile_id or eff_profile),
            prod_b64=str(out.get("snapshot_b64") or ""),
            som_b64=str(out.get("som_screenshot_b64") or ""),
            runtime_dir=_api().RUNTIME_DIR,
        )

    if out.get("idempotent_replay"):
        event = {"PENDING_APPROVAL": "interrupt_pending", "COMPLETED": "run_completed"}.get(
            out["status"], "run_unverified")
        await _api().EVENT_BUS.publish(event, {
            **metadata, "action_id": out.get("action_id") or metadata["action_id"],
            "root_run_id": out.get("root_run_id") or metadata["root_run_id"],
            "profile_id": eff_profile, "app_type": "desktop", "status": out["status"],
            "business_id": reference, "role": "guardian", "role_status": out["status"],
            "interrupt_id": out.get("interrupt_id", ""), "idempotent_replay": True,
        })
        return out

    if res.status == "PENDING_APPROVAL":
        if previous != reference:
            continuation = ""
        masked = svc._redact_sensitive_payload(dict(req.params))
        if not reference or not pending_context:
            raise HTTPException(409, detail={"error_code": "REVIEW_REQUIRED", "message": "缺少单号或审批范围"})
        if out.get("interrupt_id"):
            rec = await _api().CHECKPOINTER.aget(out["interrupt_id"])
        else:
            # Legacy adapters may report an unexecuted approval request without a checkpoint.
            rec = await _api().CHECKPOINTER.asuspend(
                run_id=res.run_id,
                idempotency_key=reference,
                tool_name=f"desktop.auto.{res.profile_id}",
                reason=res.message,
                risk_level="high",
                step_index=2,
                payload={
                    "write_phase": "PRE_SUBMIT",
                    "intent": pending_context,
                    "continuation": continuation,
                    "needs_input": masked != req.params,
                    "business_id": reference,
                    "app_type": "desktop",
                    "profile_id": res.profile_id,
                    "title_regex": req.title_regex,
                    "goal": req.goal,
                    "params": masked,
                    "dry_run_dialog_cancel": req.dry_run_dialog_cancel,
                    "window_title": res.window_title,
                    "idempotency_key": reference,
                },
            )
        out["interrupt_id"] = rec.interrupt_id
        await asyncio.to_thread(
            svc.append_run_history,
            {
                "run_id": res.run_id,
                "root_run_id": rec.run_id,
                **({"workflow_plan":out["workflow_plan"]} if "workflow_plan" in out else {}),
                "profile_id": res.profile_id,
                "app_type": "desktop",
                "idempotency_key": rec.idempotency_key,
                "business_id": reference,
                "status": "PENDING_APPROVAL",
                **svc.audit_fields(out),
                "save_verified": False,
                "summary": res.message,
                "goal": req.goal,
                "window_title": res.window_title,
                "step_timeline": step_timeline,
                "suggestions": suggestions,
                "latency_ms": res.total_ms,
                "token_used": 0,
                "audit_sha256": "",
                "interrupt_id": rec.interrupt_id,
            },
        )
        await _api().EVENT_BUS.publish(
            "interrupt_pending",
            {
                "interrupt_id": rec.interrupt_id,
                "run_id": res.run_id,
                "root_run_id": rec.run_id, "action_id": out.get("action_id", ""),
                "business_id": reference,
                "status": res.status,
                **svc.audit_fields(out),
                "save_verified": False,
                "app_type": "desktop",
                "profile_id": res.profile_id,
                "idempotency_key": rec.idempotency_key,
                "reason": res.message,
                "window_title": res.window_title,
                "goal": req.goal,
                "params": svc._redact_sensitive_payload(dict(req.params)),
                "role": "guardian",
                "role_status": "SUSPENDED",
            },
        )
        return out

    await asyncio.to_thread(
        svc.append_run_history,
        {
            "run_id": res.run_id,
            "root_run_id": out.get("root_run_id") or res.run_id,
            **({"workflow_plan":out["workflow_plan"]} if "workflow_plan" in out else {}),
            "profile_id": res.profile_id,
            "app_type": "desktop",
            "idempotency_key": f"DSK-{res.run_id}",
            "business_id": reference,
            "status": res.status,
            "save_verified": out["save_verified"],
            "summary": res.message,
            "goal": req.goal,
            "window_title": res.window_title,
            "fields_updated": res.fields_updated,
            "field_observations": out.get("field_observations", []),
            "readback_verified": res.readback_verified,
            "menu_command_executed": res.menu_command_executed,
            "button_clicked": res.button_clicked,
            "next_window": out.get("next_window",""),
            "active_page": out.get("active_page",""),
            "step_timeline": step_timeline,
            "suggestions": suggestions,
            "latency_ms": res.total_ms,
            "token_used": 0,
            "audit_sha256": res.audit_sha256,
            **svc.audit_fields(out),
        },
    )
    await publish_desktop_result(out, f"DSK-{res.run_id}")
    return out


async def publish_desktop_result(out: Dict[str, Any], key: str, *, resumed: bool = False) -> None:
    status = out["status"]
    event_type = {
        "COMPLETED": "run_completed", "FAILED": "run_failed", "INPUT_UNVERIFIED": "run_failed",
    }.get(status, "run_unverified")
    event = {
        "run_id": out["run_id"],
        "root_run_id": out.get("root_run_id") or out["run_id"],
        "business_id": out.get("business_id", ""),
        "save_verified": out.get("save_verified", False),
        "button_clicked": out.get("button_clicked", ""),
        "field_observations": out.get("field_observations", []),
        "next_window": out.get("next_window",""),
        "active_page": out.get("active_page",""),
        "menu_command_executed": out.get("menu_command_executed", ""),
        "app_type": "desktop",
        "profile_id": out["profile_id"],
        "idempotency_key": key,
        "status": out["status"],
        "message": out["message"],
        **svc.audit_fields(out),
        "model_name": out["tier_used"],
        "step_timeline": out.get("step_timeline", []),
        "suggestions": out.get("suggestions", []),
        "role": "auditor",
        "role_status": status,
    }
    event["screenshot_b64"] = out.get("snapshot_b64", "")
    event["som_screenshot_b64"] = out.get("som_screenshot_b64", "")
    await _api().EVENT_BUS.publish(event_type, event)
