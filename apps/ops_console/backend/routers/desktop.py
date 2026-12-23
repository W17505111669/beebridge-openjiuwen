"""Windows 原生桌面老软件窗口枚举、自动发现、快照预览与零配置执行 HTTP REST 路由。"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
from typing import Any, Dict, Tuple

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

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
from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile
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


@router.post("/api/desktop/auto-run", dependencies=[Depends(require_console_auth)])
async def auto_run_desktop_app_api(req: DesktopAutoRunRequest) -> Dict[str, Any]:
    _api().EVENT_BUS.bind_loop()
    eff_profile = req.profile_id.strip() or "desktop-auto"
    await _api().EVENT_BUS.publish(
        "run_started",
        {
            "app_type": "desktop",
            "profile_id": eff_profile,
            "idempotency_key": f"DSK-{eff_profile[:12]}",
            "vendor": req.goal or req.title_regex,
            "amount": 0,
            "role": "leader",
            "role_status": "RUNNING",
        },
    )
    try:
        agent = DesktopAutoAgent(skills_root=_api().SKILLS_ROOT, audit_ledger=_api().LEDGER)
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
                "profile_id": eff_profile,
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
    step_timeline = list(getattr(res, "step_timeline", []) or [])
    suggestions = list(getattr(res, "suggestions", []) or [])
    if out.get("snapshot_b64") or out.get("som_screenshot_b64"):
        _api().EVENT_BUS.set_profile_screenshots(
            res.profile_id or eff_profile,
            prod_b64=str(out.get("snapshot_b64") or ""),
            som_b64=str(out.get("som_screenshot_b64") or ""),
            runtime_dir=_api().RUNTIME_DIR,
        )

    if res.status == "PENDING_APPROVAL":
        rec = await _api().CHECKPOINTER.asuspend(
            run_id=res.run_id,
            idempotency_key=f"DSK-{res.run_id}",
            tool_name=f"desktop.auto.{res.profile_id}",
            reason=res.message,
            risk_level="high",
            step_index=2,
            payload={
                "app_type": "desktop",
                "profile_id": res.profile_id,
                "title_regex": req.title_regex,
                "goal": req.goal,
                "params": svc._redact_sensitive_payload(dict(req.params)),
                "dry_run_dialog_cancel": req.dry_run_dialog_cancel,
                "window_title": res.window_title,
                "idempotency_key": f"DSK-{res.run_id}",
            },
        )
        out["interrupt_id"] = rec.interrupt_id
        await _api().EVENT_BUS.publish(
            "interrupt_pending",
            {
                "interrupt_id": rec.interrupt_id,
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
        await asyncio.to_thread(
            svc.append_run_history,
            {
                "run_id": res.run_id,
                "profile_id": res.profile_id,
                "app_type": "desktop",
                "idempotency_key": rec.idempotency_key,
                "status": "PENDING_APPROVAL",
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
        return out

    await _api().EVENT_BUS.publish(
        "run_completed",
        {
            "run_id": res.run_id,
            "app_type": "desktop",
            "profile_id": res.profile_id,
            "idempotency_key": f"DSK-{res.run_id}",
            "status": res.status,
            "audit_sha256": res.audit_sha256,
            "model_name": res.tier_used,
            "step_timeline": step_timeline,
            "suggestions": suggestions,
            "screenshot_b64": out.get("snapshot_b64", ""),
            "som_screenshot_b64": out.get("som_screenshot_b64", ""),
            "role": "auditor",
            "role_status": res.status if res.status == "NO_MATCH" else "COMPLETED",
        },
    )
    await asyncio.to_thread(
        svc.append_run_history,
        {
            "run_id": res.run_id,
            "profile_id": res.profile_id,
            "app_type": "desktop",
            "idempotency_key": f"DSK-{res.run_id}",
            "status": res.status,
            "summary": res.message,
            "goal": req.goal,
            "window_title": res.window_title,
            "fields_updated": res.fields_updated,
            "menu_command_executed": res.menu_command_executed,
            "button_clicked": res.button_clicked,
            "step_timeline": step_timeline,
            "suggestions": suggestions,
            "latency_ms": res.total_ms,
            "token_used": 0,
            "audit_sha256": res.audit_sha256,
        },
    )
    return out
