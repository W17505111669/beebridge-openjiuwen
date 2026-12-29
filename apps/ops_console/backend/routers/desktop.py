"""Windows 原生桌面老软件窗口枚举、自动发现、快照预览与零配置执行 HTTP REST 路由。"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
from typing import Any, Dict, Tuple, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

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
    preview_target,
    list_visible_desktop_windows,
)
from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent
from packages.openjiuwen_legacy_mcp import desktop_flow, desktop_target, desktop_session, desktop_draft
from packages.openjiuwen_legacy_mcp import desktop_actions, desktop_api, desktop_register, desktop_review
from packages.openjiuwen_legacy_mcp.desktop_adapter import Win32DesktopBackend
from packages.openjiuwen_legacy_mcp.desktop_sparse import SparseScan
from packages.openjiuwen_legacy_mcp import desktop_context_click as context_click
from packages.openjiuwen_legacy_mcp.desktop_outcome import business_id
from packages.openjiuwen_legacy_mcp.desktop_diagnostics import attached_failure
from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile
from packages.openjiuwen_legacy_mcp.user_settings import load_user_settings
from packages.twin_sandbox.profiles import (
    delete_desktop_profile,
    generate_desktop_mcp_tool_schema,
    list_desktop_profiles,
    register_desktop_profile,
    validate_desktop_profile_id,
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


def _observation_failure(exc, pattern, default_code, *, open_only=False):
    status, code = _classify_desktop_exception(exc, default_code=default_code)
    diagnostic = attached_failure(exc, pattern, open_only=open_only)
    detail = {"error_code": code, "message": "无法完成桌面观察，请在本机核对窗口状态。"}
    if diagnostic:
        detail.update(diagnostic=diagnostic, message=diagnostic["next_step"])
        logger.warning("Desktop observation stopped (%s, %s)", diagnostic["correlation_id"], diagnostic["reason"])
    else:
        logger.warning("Desktop observation stopped (%s)", code)
    return HTTPException(status, detail=detail)


class DesktopDiscoverRequest(BaseModel):
    title_regex: str
    window_pin: str = Field(default="", pattern=r"^(?:[0-9a-f]{64})?$")
    profile_id: str = ""
    executable_name: str = ""
    save_profile: bool = False
    capture_preview: bool = True
    enable_ai_enhance: bool = False


class DesktopSnapshotRequest(BaseModel):
    title_regex: str
    profile_id: str = "desktop-preview"


class DesktopProfileSaveRequest(BaseModel):
    profile: Dict[str, Any]


class TeamOptions(BaseModel):
    use_team: bool = Field(default=False, strict=True)
    allow_remote_team: bool = Field(default=False, strict=True)
    assist_layout: bool = Field(default=False, strict=True)


class DesktopAutoRunRequest(TeamOptions):
    title_regex: str
    profile_id: str = ""
    goal: str = ""
    params: Dict[str, Any] = Field(default_factory=dict)
    approved: bool = False
    approval_request: str = Field(default="",pattern=r"^(?:[a-f0-9]{64})?$")
    auto_save: bool = Field(default=False, strict=True)
    dismiss_save_notice: bool = Field(default=False, strict=True)
    save_with_receipt: bool = Field(default=False, strict=True)
    dry_run_dialog_cancel: bool = False
    save_profile: bool = False


class WorkflowRequest(TeamOptions):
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
    briefs = await _task_briefs(req)
    try:
        with desktop_session.exclusive(_api().RUNTIME_DIR, workflow=True):
            backend = Win32DesktopBackend()
            if hasattr(backend,"window_binding"):
                profile = desktop_session.registered_profile(_api().get_desktop_profiles_dir(), req.profile_id)
                backend.window_binding = profile.window_binding if profile else ""
            target = desktop_target.WindowLease.capture(backend, req.title_regex)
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
                    with desktop_flow.verified_owners(route):
                        result = await _run_desktop(DesktopAutoRunRequest(
                            title_regex="^"+re.escape(target.title)+"$",profile_id=req.profile_id,
                            goal=step.goal,params=params,dry_run_dialog_cancel=req.dry_run_dialog_cancel,
                            use_team=req.use_team,allow_remote_team=req.allow_remote_team,assist_layout=req.assist_layout),
                            continuation=result.get("action_id", ""), previous=reference,
                            workflow_root=result.get("root_run_id", ""), briefs=briefs,
                            previous_steps=tuple(row["status"] for row in reports))
                finally:
                    desktop_flow.bound_plan.reset(plan)
                    desktop_flow.bound_step.reset(token)
                reference = result.get("business_id") or reference
                advance = not monitor or req.dry_run_dialog_cancel or monitor.may_advance(index,result)
                report = {k: result.get(k) for k in ("status","message","run_id","window_title","business_id",
                          "action_id","root_run_id","evidence_level","active_page","next_window","save_verified","interrupt_id","audit_sha256","field_observations")}
                report["step_timeline"] = result.get("step_timeline",[])
                reports.append(dict(report,step=index+1,goal=step.goal))
                if monitor:
                    reports[-1]["plan_node"] = monitor.steps[index]["node"]
                if req.dry_run_dialog_cancel:
                    result["message"] = ("已检查步骤结构和首窗。演练不会翻页或打开子窗，后续窗口将在实际执行时核验。"
                                         + str(result.get("message") or ""))
                    break
                if not advance:
                    break
                if result["status"] not in {"WINDOW_OPENED","BACKFILLED","NAVIGATED","AWAITING_CONFIRMATION"}:
                    break
    except desktop_target.WindowRefused as exc:
        result={"status":exc.status,"message":str(exc),"save_verified":False,"suggestions":list(exc.titles)}
    if reports:
        result["step_timeline"] = [dict(event,step_id=row["step"]) for row in reports
                                   for event in row.get("step_timeline",[]) if isinstance(event,dict)]
        result["token_used"] = sum(e.get("tokens") or 0 for e in result["step_timeline"])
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


def retain_desktop_policy(directory, profile):
    prior=desktop_session.registered_profile(directory,profile.profile_id)
    if prior:
        if prior.executable_name and prior.executable_name.casefold()!=profile.executable_name.casefold():
            raise HTTPException(409,detail=dict(error_code="WINDOW_CHANGED",message="应用编号已绑定其他程序。"))
        for name in ("high_risk_actions","high_risk_threshold_field","high_risk_threshold_value",
                     "require_approval_for_high_risk"):
            setattr(profile,name,getattr(prior,name))


def _layout_resolver(backend, *, explicit=False, target="vlm"):
    """Resolve only when the native pass triggers a layout scan, never on every field read."""
    def resolve():
        from .settings import _resolve_active_secret
        from packages.openjiuwen_legacy_mcp.desktop_models import endpoint, flash_mode
        api=_api()
        settings=load_user_settings(api.RUNTIME_DIR)
        bound=bool(getattr(backend,"window_pin","") or getattr(backend,"window_binding",""))
        # A selected/bound window can use this installation's layout-only opt-in.
        # Ordinary installations, text permissions and local-only mode do not grant it.
        automatic=bound and flash_mode() and settings.desktop_sparse_layout_remote
        secret=_resolve_active_secret(api.get_profile_vault(),target+"_api_key",target.upper()+"_API_KEY")
        return endpoint(settings,secret,bool(explicit or automatic),target)
    return resolve


@router.post("/api/desktop/discover", dependencies=[Depends(require_console_auth)])
async def discover_desktop_app_api(req: DesktopDiscoverRequest) -> Dict[str, Any]:
    persist_dir = _api().get_desktop_profiles_dir()
    capture_preview = req.capture_preview and os.getenv("BEEBRIDGE_WINDOWS_VISION") != "1"
    discovery=None
    try:
        if req.profile_id.strip():
            validate_desktop_profile_id(req.profile_id.strip())
        agent = DesktopAutoAgent(skills_root=_api().SKILLS_ROOT, audit_ledger=_api().LEDGER)
        backend = getattr(agent, "backend", None)
        if isinstance(backend, Win32DesktopBackend):
            backend.window_pin = req.window_pin
            if not req.window_pin and req.profile_id:
                prior = desktop_session.registered_profile(persist_dir, req.profile_id)
                if prior and prior.window_title_regex == req.title_regex:
                    backend.window_binding = prior.window_binding
        elif req.window_pin:
            raise desktop_target.WindowRefused("WINDOW_CHANGED", "当前环境无法核对所选窗口。")
        bound = await asyncio.to_thread(preview_target, backend, req.title_regex) if isinstance(
            backend, Win32DesktopBackend) else None
        connection = await asyncio.to_thread(desktop_api.connect, persist_dir.parent, req.profile_id.strip(),
                                             bound[0]) if persist_dir and req.profile_id and bound else None
        if bound and capture_preview:
            if ((req.window_pin or getattr(backend,"window_binding","")) and req.executable_name
                    and backend._get_process_name(bound[0].pid).casefold()!=req.executable_name.casefold()):
                raise desktop_target.WindowRefused("WINDOW_CHANGED","已选窗口所属程序已变化。")
            discovery=SparseScan(bound[0],_layout_resolver(backend,explicit=req.enable_ai_enhance),preview=True,
                runtime=_api().RUNTIME_DIR,profile=req.profile_id or req.executable_name,
                resolve_main=_layout_resolver(backend,target="llm"))
            agent.discovery=discovery
        prof, ctrl_count, disc_ms = await asyncio.to_thread(
            agent.auto_discover,
            req.title_regex,
            profile_id=req.profile_id.strip(),
            executable_name=req.executable_name.strip(),
            save_profile=False,  # Persist once below, after the requested observations.
            profiles_dir=persist_dir,
        )
        validate_desktop_profile_id(prof.profile_id)
        if bound:
            await asyncio.to_thread(bound[0].check)
            if req.window_pin or backend.window_binding:
                if req.executable_name and backend._get_process_name(bound[0].pid).casefold() != req.executable_name.casefold():
                    raise desktop_target.WindowRefused("WINDOW_CHANGED", "已选窗口所属程序已变化。")
                prof.window_binding = await asyncio.to_thread(backend.binding_for, bound[0].hwnd)
                await asyncio.to_thread(bound[0].check)
    except HTTPException:
        raise
    except Exception as exc:
        raise _observation_failure(exc, req.title_regex, "DESKTOP_DISCOVER_ERROR",
                                   open_only=not req.save_profile) from None

    preview: Dict[str, Any] = {}
    preview_diagnostic = None
    if capture_preview:
        try:
            preview = await asyncio.to_thread(
                capture_desktop_window_preview,
                req.title_regex,
                profile_id=prof.profile_id,
                **({"backend": backend,"discovery":discovery} if bound else {}),
            )
            if not preview.get("screenshot_b64"):
                raise desktop_target.WindowRefused("IMAGE_CAPTURE_FAILED", "窗口图像不可用。")
            if bound:
                lease, rect = bound
                await asyncio.to_thread(lease.check)
                if preview.get("hwnd") != lease.hwnd or tuple(preview.get("window_rect", ())) != rect:
                    raise desktop_target.WindowRefused("WINDOW_CHANGED", "预览窗口与识别窗口不符。")
        except Exception as exc:
            preview = {}
            error = _observation_failure(exc, req.title_regex, "DESKTOP_SNAPSHOT_ERROR")
            if req.enable_ai_enhance:
                raise error from None
            preview_diagnostic = error.detail.get("diagnostic")

    if req.enable_ai_enhance and capture_preview and not (discovery and discovery.used):
        original_id = prof.profile_id
        try:
            _, _enhance_meta = await enhance_desktop_profile_with_vlm(
                prof,
                str(preview.get("som_screenshot_b64") or ""),
                str(preview.get("screenshot_b64") or ""),
                runtime_dir=_api().RUNTIME_DIR,
                vault=_api().get_profile_vault(),
            )
            # Never rename, remove or reclassify the controls based on a picture.
            prof = prof.model_copy(update={"ai_enhancement": _enhance_meta})
        except Exception:
            logger.warning("Desktop profile enhancement unavailable")
        if prof.profile_id != original_id:
            raise HTTPException(422, detail={"error_code": "INVALID_DESKTOP_REQUEST", "message": "识别目标已变化。"})

    if req.save_profile:
        retain_desktop_policy(persist_dir,prof)
        try:
            prior=await asyncio.to_thread(desktop_session.registered_profile,persist_dir,prof.profile_id)
            if prior:
                prof=await asyncio.to_thread(context_click.retain,_api().RUNTIME_DIR,prior,prof)
        except desktop_target.WindowRefused as exc:
            raise HTTPException(409,detail={"error_code":exc.status,"message":str(exc)}) from exc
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

    if preview.get("screenshot_b64") or preview.get("som_screenshot_b64"):
        _api().EVENT_BUS.set_profile_screenshots(
            prof.profile_id,
            prod_b64=str(preview.get("screenshot_b64") or ""),
            som_b64=str(preview.get("som_screenshot_b64") or ""),
            runtime_dir=_api().RUNTIME_DIR,
        )

    selection=None
    if discovery and preview.get("screenshot_b64") and getattr(prof,"window_binding",""):
        try:
            selection=await asyncio.to_thread(context_click.offer,discovery,prof,req.save_profile)
        except Exception:
            logger.warning("Visual region selection unavailable; rescan required")
    return {
        "status": "DISCOVERED",
        **({"visual_selection":selection} if selection else {}),
        "access": desktop_api.describe(connection),
        **({"preview_diagnostic": preview_diagnostic} if preview_diagnostic else {}),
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
        "recognition": discovery.evidence() if discovery else {},
        "disabled_controls_skipped": prof.disabled_controls_skipped,
    }


class RegionInputRequest(BaseModel):
    model_config=ConfigDict(strict=True,extra="forbid")
    ticket:str=Field(pattern=r"^[0-9a-f]{64}$")
    scan_id:str=Field(pattern=r"^\d{8}-\d{6}-\d{6}-[0-9a-f]{12}$")
    region:str=Field(pattern=r"^V[0-9]{2}$")
    name:str=Field(min_length=1,max_length=48)
    confirm_registration:bool


@router.post("/api/desktop/visual-input",dependencies=[Depends(require_console_auth)])
async def register_visual_input(req:RegionInputRequest,response:Response):
    response.headers["Cache-Control"]="no-store"
    if not req.confirm_registration or os.getenv("BEEBRIDGE_WINDOWS_VISION")=="1":
        raise HTTPException(403,detail={"error_code":"REGISTRATION_REQUIRED","message":"请确认添加该文字框。"})
    api=_api()
    async def locked():
        with desktop_session.exclusive(api.RUNTIME_DIR):
            return await context_click.bind(api.RUNTIME_DIR,api.get_desktop_profiles_dir(),api.LEDGER,req)
    try:
        return await asyncio.shield(locked())
    except desktop_target.WindowRefused as exc:
        raise HTTPException(409,detail={"error_code":exc.status,"message":str(exc)}) from exc
    except Exception:
        raise HTTPException(409,detail={"error_code":"REGISTRATION_UNVERIFIED",
            "message":"未能核实登记结果，请检查操作台的字段列表。本次未点击或输入。"}) from None


@router.post("/api/desktop/snapshot", dependencies=[Depends(require_console_auth)])
async def snapshot_desktop_window_api(req: DesktopSnapshotRequest) -> Dict[str, Any]:
    """只读抓拍桌面窗口实时画面与 SoM 红框标注图（0 真实点击）。"""
    if os.getenv("BEEBRIDGE_WINDOWS_VISION") == "1":
        raise HTTPException(403, detail={"error_code": "FRAME_REVIEW_REQUIRED", "message": "请使用已绑定窗口的空白表单预览。"})
    eff_profile = req.profile_id.strip() or "desktop-preview"
    try:
        validate_desktop_profile_id(eff_profile)
        declaration = desktop_session.registered_profile(_api().get_desktop_profiles_dir(), eff_profile)
        options = {}
        if declaration and declaration.window_binding:
            selected = Win32DesktopBackend()
            selected.window_binding = declaration.window_binding
            options["backend"] = selected
        preview = await asyncio.to_thread(
            capture_desktop_window_preview,
            req.title_regex,
            profile_id=eff_profile,
            **options,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _observation_failure(exc, req.title_regex, "DESKTOP_SNAPSHOT_ERROR") from None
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
        validate_desktop_profile_id(prof.profile_id)
        if any(context_click.visual(c) for c in prof.controls):
            context_click.validate_profile(_api().RUNTIME_DIR,prof)
    except Exception as exc:
        raise HTTPException(status_code=422, detail={"error_code": "INVALID_DESKTOP_PROFILE", "message": str(exc)}) from exc
    saved = await asyncio.to_thread(
        register_desktop_profile,
        prof,
        persist_dir=_api().get_desktop_profiles_dir(),
    )
    context_click.enrolled(saved)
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


class DesktopNewFormRequest(BaseModel):
    model_config=ConfigDict(strict=True,extra="forbid")
    profile_id: str=Field(min_length=1)
    title_regex: str=Field(min_length=1,max_length=1024)


class LiveChoicesRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    profile_id: str = Field(min_length=1, max_length=200)
    window_binding: str = Field(min_length=1, max_length=256)


class DesktopQuestion(LiveChoicesRequest):
    question: str = Field(min_length=1, max_length=600)
    provided: list[str] = Field(default_factory=list, max_length=256)
    run_id: str = Field(default="", max_length=120)
    allow_remote: bool = False


class DesktopApiDocument(LiveChoicesRequest):
    document: str = Field(min_length=2,max_length=1_000_000)


def _bound_observation(directory, req):
    validate_desktop_profile_id(req.profile_id)
    profile = desktop_session.registered_profile(directory, req.profile_id)
    if not profile or profile.profile_id != req.profile_id or profile.window_binding != req.window_binding:
        raise desktop_target.WindowRefused("WINDOW_CHANGED", "应用配置已变化，请重新选窗。")
    return profile


def _current_window(profile):
    be = Win32DesktopBackend()
    be.window_binding = profile.window_binding
    lease = desktop_target.WindowLease.capture(be, profile.window_title_regex)
    desktop_session.application(be, lease.pid, lease.title, profile)
    return lease


@router.post("/api/desktop/openapi-preview", dependencies=[Depends(require_console_auth)])
async def inspect_api_document(req: DesktopApiDocument, response: Response) -> Dict[str, Any]:
    """Only parse the local file. Never follow servers, links, examples or remote references."""
    from packages.openjiuwen_legacy_mcp import desktop_openapi
    response.headers["Cache-Control"]="no-store"
    directory=_api().get_desktop_profiles_dir()
    def inspect():
        profile=_bound_observation(directory,req)
        candidates=desktop_openapi.discover(desktop_openapi.parse(req.document),profile)
        return dict(candidates=candidates)
    try:
        return await asyncio.to_thread(inspect)
    except desktop_target.WindowRefused as exc:
        raise HTTPException(409,detail=dict(error_code=exc.status,message=str(exc))) from exc
    except (KeyError,ValueError,TypeError,AttributeError,RecursionError) as exc:
        raise HTTPException(422,detail=dict(error_code="INVALID_API_DOCUMENT",
                            message="请使用有效的 OpenAPI 3.0 或 3.1 JSON 说明文件。")) from exc


@router.post("/api/desktop/ask", dependencies=[Depends(require_console_auth)])
async def ask_desktop(req: DesktopQuestion, response: Response, request: Request) -> Dict[str, Any]:
    """Read the enrolled screen and diagnostic categories, without a permit for any UI action."""
    from packages.openjiuwen_legacy_mcp import desktop_combo, desktop_help
    from packages.openjiuwen_legacy_mcp.storage_utils import locked_read_json
    from .settings import _resolve_active_secret
    response.headers["Cache-Control"] = "no-store"
    api = _api()
    directory = api.get_desktop_profiles_dir()
    def inspect():
        profile = _bound_observation(directory, req)
        records = locked_read_json(api.get_run_history_path(), [])
        latest = desktop_help.recent(records, profile.profile_id, req.run_id)
        if req.run_id and not latest:
            raise desktop_target.WindowRefused("REVIEW_REQUIRED", "该运行记录与当前应用不匹配。")
        choices, notices, state = [], [], "live"
        try:
            lease = _current_window(profile)
            connection = desktop_api.connect(directory.parent, profile.profile_id, lease)
            choices = desktop_combo.read_choices(lease, profile, connection)
            controls = lease.backend.inspect_controls(lease.hwnd)
            visible = {node.control_id for node in controls if node.enabled and node.visible}
            if any(c.automation_id.isdecimal() and c.automation_id not in visible
                   for c in profile.controls if c.action=="set_text"):
                state = "WINDOW_CHANGED"
            notices = desktop_help.inspect_notice(controls)
            lease.check()
        except desktop_target.WindowRefused as exc:
            state = exc.status if exc.status in {"WINDOW_BLOCKED","WINDOW_CHANGED","WINDOW_AMBIGUOUS"} else "unverified"
        except Exception:
            state = "unverified"
        if _bound_observation(directory, req) != profile:
            raise desktop_target.WindowRefused("WINDOW_CHANGED", "读取过程中应用配置已变化。")
        context=desktop_help.facts(profile,latest,req.provided,state,choices,notices=notices)
        return context,desktop_help.diagnostic_views(records,profile.profile_id,latest)
    async def locked():
        with desktop_session.exclusive(directory.parent):
            return await asyncio.to_thread(inspect)
    try:
        context,views = await asyncio.shield(locked())
    except desktop_target.WindowRefused as exc:
        raise HTTPException(409,detail=dict(error_code=exc.status,message=str(exc))) from exc
    except Exception as exc:
        raise HTTPException(409,detail=dict(error_code="CONTROL_SCAN_FAILED",message="无法核对当前应用及运行记录。")) from exc
    # Never hold the desktop lock while waiting for inference. An answer is
    # scoped to the original observation and cannot submit another request.
    settings = await asyncio.to_thread(load_user_settings, api.RUNTIME_DIR)
    secret = await asyncio.to_thread(_resolve_active_secret,api.get_profile_vault(),"llm_api_key","LLM_API_KEY")
    import hashlib
    import secrets
    session=request.cookies.get("bb_desktop_chat","")
    if not re.fullmatch(r"[a-f0-9]{64}",session):
        session=secrets.token_hex(32)
    response.set_cookie("bb_desktop_chat",session,httponly=True,samesite="strict",path="/api/desktop/ask",
                        secure=request.url.scheme=="https",max_age=1800)
    # No shared history between profiles, different window bindings or console principals.
    identity=request.headers.get("Authorization","")
    scope=hashlib.sha256(repr((req.profile_id,req.window_binding,identity)).encode()).hexdigest()
    async def refresh():
        try:
            fresh,_=await asyncio.shield(locked())
            return fresh
        except (desktop_target.WindowRefused,HTTPException):
            return {"window":"unavailable"}
    reply = await desktop_help.answer(req.question,context,settings,secret,req.allow_remote,
                                      views=views,refresh=refresh,session=session,history_scope=scope)
    return dict(reply,window=context["window"],status=context["status"])


@router.post("/api/desktop/choices", dependencies=[Depends(require_console_auth)])
async def live_choices(req: LiveChoicesRequest, response: Response) -> Dict[str, Any]:
    """Read only the enrolled window, without trusting client-side locators."""
    from packages.openjiuwen_legacy_mcp import desktop_combo
    response.headers["Cache-Control"] = "no-store"
    directory = _api().get_desktop_profiles_dir()
    def inspect():
        profile = _bound_observation(directory, req)
        lease = _current_window(profile)
        connection = desktop_api.connect(directory.parent, profile.profile_id, lease)
        choices = desktop_combo.read_choices(lease, profile, connection)
        lease.check()
        if desktop_session.registered_profile(directory, req.profile_id) != profile:
            raise desktop_target.WindowRefused("WINDOW_CHANGED", "读取选项时应用配置已变化。")
        from packages.openjiuwen_legacy_mcp.desktop_models import endpoint,probe_state
        settings = load_user_settings(_api().RUNTIME_DIR)
        local = endpoint(settings, "", False)
        from .settings import _resolve_active_secret
        secret = _resolve_active_secret(_api().get_profile_vault(),"llm_api_key","LLM_API_KEY")
        remote = endpoint(settings,secret,True,fallback=False) if not local else None
        visual_secret=_resolve_active_secret(_api().get_profile_vault(),"vlm_api_key","VLM_API_KEY")
        visual=endpoint(settings,visual_secret,True,"vlm")
        return dict(choices=choices, access=desktop_api.describe(connection), local_model=local[1] if local else "",
                    text_status=probe_state("llm",local or remote), vision_status=probe_state("vlm",visual),
                    remote_model=remote[1] if remote else "")
    try:
        async def locked():
            with desktop_session.exclusive(directory.parent):
                return await asyncio.to_thread(inspect)
        return await asyncio.shield(locked())
    except desktop_target.WindowRefused as exc:
        raise HTTPException(409,detail=dict(error_code=exc.status,message=str(exc))) from exc
    except Exception as exc:
        raise HTTPException(409,detail=dict(error_code="CONTROL_SCAN_FAILED",message="未能核对选项，请重新识别。")) from exc


@router.post("/api/desktop/new-form", dependencies=[Depends(require_console_auth)])
async def new_desktop_form(req: DesktopNewFormRequest) -> Dict[str, Any]:
    try:
        validate_desktop_profile_id(req.profile_id)
    except ValueError as exc:
        raise HTTPException(422,detail=dict(error_code="INVALID_DESKTOP_PROFILE",message="无效的应用编号。")) from exc
    await svc.ensure_operation_store()
    api=_api()
    async def locked():
        with desktop_session.exclusive(api.RUNTIME_DIR):
            settings=await asyncio.to_thread(load_user_settings,api.RUNTIME_DIR)
            return await asyncio.to_thread(desktop_actions.create_form,api.RUNTIME_DIR/"web_requests.db",
                api.LEDGER,api.get_desktop_profiles_dir(),req.profile_id,req.title_regex,settings.high_amount_threshold)
    try:
        return await asyncio.shield(locked())
    except desktop_target.WindowRefused as exc:
        raise HTTPException(409,detail=dict(error_code=exc.status,message=str(exc))) from exc
    except Exception as exc:
        import traceback
        trace = [(f.name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-5:]]
        logger.warning("New form stopped (%s, %s)", type(exc).__name__, trace)
        raise HTTPException(409,detail=dict(error_code="REVIEW_REQUIRED",message="未能核实新建结果，请核对原窗口。")) from exc


class DesktopReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    decision: Literal["check", "saved", "unsaved"]
    token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.post("/api/desktop/review", dependencies=[Depends(require_console_auth)])
async def review_desktop_fill(req: DesktopReviewRequest) -> Dict[str, Any]:
    await svc.ensure_operation_store()
    api = _api()

    def observe(profile_id, ids):
        return desktop_register.lookup(api.get_desktop_profiles_dir(), profile_id, ids)

    async def locked():
        with desktop_session.exclusive(api.RUNTIME_DIR):
            return await asyncio.to_thread(
                desktop_review.resolve, api.RUNTIME_DIR / "web_requests.db", api.LEDGER,
                req.action_id, req.decision, req.token, observe,
            )

    try:
        return await asyncio.shield(locked())
    except desktop_target.WindowRefused as exc:
        raise HTTPException(409, detail=dict(error_code=exc.status, message=str(exc))) from exc
    except desktop_review.Refused as exc:
        raise HTTPException(409, detail=dict(error_code=str(exc), message="核对依据缺失或已变化，请重新查账。")) from exc
    except Exception as exc:
        raise HTTPException(503, detail=dict(error_code="REVIEW_UNAVAILABLE", message="无法核对原动作，未确认结果。")) from exc


@router.post("/api/desktop/auto-run", dependencies=[Depends(require_console_auth)])
async def auto_run_desktop_app_api(req: DesktopAutoRunRequest) -> Dict[str, Any]:
    return await _run_desktop(req)


async def _task_briefs(req):
    if not req.use_team:
        return None
    from packages.swarm_agents.desktop_briefs import BriefError, load_briefs
    try:
        return await asyncio.to_thread(load_briefs)
    except BriefError as exc:
        raise HTTPException(409,detail={"error_code":"ROLE_DOCUMENT_INVALID","message":str(exc)}) from exc


async def _configure_team(agent, req, metadata, profile, briefs, previous_steps=()):
    from .settings import _resolve_active_secret
    from packages.openjiuwen_legacy_mcp.desktop_models import endpoint
    from packages.swarm_agents.desktop_team import DesktopTeam

    agent.desktop_model = None
    if not req.use_team:
        return None
    settings = await asyncio.to_thread(load_user_settings, _api().RUNTIME_DIR)
    secret = await asyncio.to_thread(_resolve_active_secret, _api().get_profile_vault(), "llm_api_key","LLM_API_KEY")
    agent.desktop_model = endpoint(settings, secret, req.allow_remote_team)

    async def publish(event):
        await _api().EVENT_BUS.publish("desktop_agent", {**metadata, **event, "app_type":"desktop",
            "profile_id":profile, "role_status": {"loaded":"RUNNING","tool":"RUNNING","requested":"RUNNING","verified":"COMPLETED",
                    "unconfirmed":"SUSPENDED",
                    "LLM":"COMPLETED"}.get(event["status"],"FAILED")})

    vision=None
    if req.assist_layout:
        visual_key=await asyncio.to_thread(_resolve_active_secret,_api().get_profile_vault(),"vlm_api_key","VLM_API_KEY")
        vision=endpoint(settings,visual_key,req.allow_remote_team,"vlm")
    agent.team = DesktopTeam(agent.desktop_model, publish=publish, vision=vision, briefs=briefs, directed=True,
                             runtime=_api().RUNTIME_DIR,run_id=metadata["run_id"],previous_steps=previous_steps)
    return agent.team


async def _run_desktop(req: DesktopAutoRunRequest, *, continuation: str = "", previous: str = "",
                       workflow_root: str = "", briefs=None, previous_steps=(), excel_row=None) -> Dict[str, Any]:
    from packages.openjiuwen_legacy_mcp.desktop_cua_protocol import instruction
    cua_request=instruction(req.goal)
    if cua_request is not None:
        if (not cua_request or len(cua_request)>500 or not req.profile_id or not req.use_team or req.auto_save
                or req.save_with_receipt or req.approved or req.approval_request or req.dismiss_save_notice
                or workflow_root or continuation or desktop_flow.bound_plan.get() or desktop_flow.bound_step.get()):
            raise HTTPException(422,detail={"error_code":"INVALID_DESKTOP_REQUEST",
                "message":"CUA 仅支持已登记窗口的单步任务。请启用六个 Agent，填写操作要求并关闭保存、审批与分步模式。"})
        # The user's free-form direction remains local to this task. Do not persist it as a menu command.
        req=req.model_copy(update={"goal":"CUA · 定向任务"})
    editing = desktop_draft.requested(
        goal="" if cua_request is not None else req.goal,auto_save=req.auto_save,receipt=req.save_with_receipt,
        approval=req.approved or req.approval_request,
        workflow=workflow_root or continuation or desktop_flow.bound_plan.get() or desktop_flow.bound_step.get())
    if req.use_team and briefs is None:
        try:
            briefs = await _task_briefs(req)
        except HTTPException as exc:
            if not editing or not isinstance(exc.detail,dict) or exc.detail.get("error_code")!="ROLE_DOCUMENT_INVALID":
                raise
            logger.warning("Draft will use local input matching without role documents")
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
        agent.cua_request = cua_request
        agent.checkpointer = _api().CHECKPOINTER
        agent.workflow_root = workflow_root
        agent.continuation = continuation
        agent.continuation_document = previous
        agent.standalone_steps = desktop_flow.bound_step.get() is None
        agent.auto_save = req.auto_save
        agent.dismiss_save_notice = req.auto_save and req.dismiss_save_notice
        agent.save_with_receipt = req.save_with_receipt
        agent.approval_request = req.approval_request
        agent.excel_row = excel_row
        agent.plan_context = desktop_flow.bound_plan.get()
        if (not excel_row and os.getenv("BEEBRIDGE_WINDOWS_VISION")!="1"
                and isinstance(getattr(agent,"backend",None), Win32DesktopBackend)):
            agent.layout_resolver=_layout_resolver(agent.backend,explicit=(
                req.use_team and req.assist_layout and req.allow_remote_team))
            agent.layout_main=_layout_resolver(agent.backend,target="llm",explicit=(
                req.use_team and req.allow_remote_team))
        await configure_desktop_threshold(agent)
        team = None
        if not editing or briefs is not None:
            try:
                team = await _configure_team(agent, req, metadata, eff_profile, briefs, previous_steps)
            except (ValueError, OSError, RuntimeError) as exc:
                if not editing:
                    raise
                logger.warning("Draft will use local matching (%s)", type(exc).__name__)
        res = await agent.auto_run(
            title_regex=req.title_regex,
            profile_id=req.profile_id.strip(),
            goal="" if cua_request is not None else req.goal,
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
    step_timeline = list(getattr(res, "step_timeline", []) or [])
    if editing and req.use_team and team is None:
        step_timeline.append(dict(step="agent_evidence",status="advisory",
                                  detail="蜂群不可用，本次仅使用本机控件匹配。"))
    if team:
        step_timeline = team.continue_report(step_timeline)
    scan=getattr(agent,"discovery",None)
    if (isinstance(scan,SparseScan) and scan.metadata and
            not any(e.get("step")=="desktop_recognition" for e in step_timeline)):
        step_timeline.insert(0,scan.event())
    deltas = getattr(agent,"deltas",[])
    if team and team.started:
        from packages.openjiuwen_legacy_mcp.desktop_help import reason_code, readback_evidence
        await team.finish(dict(status=res.status, cause=reason_code(res.message) if res.status not in
                               {"SAVED","DRY_RUN","COMPLETED"} else "", preflight=req.dry_run_dialog_cancel,
                               attempted=bool(out.get("save_attempted") or out.get("button_clicked")
                               or out.get("fields_updated") or any(r.get("attempted") for r in out.get("field_observations") or [])),
                               submit_attempted=bool(out.get("save_attempted") or out.get("button_clicked")
                                                     or out.get("menu_command_executed")),
                               attempted_fields=sum(r.get("attempted") is True for r in out.get("field_observations") or []),
                               unchanged_fields=sum(r.get("unchanged_verified") is True for r in out.get("field_observations") or []),
                               replay=bool(out.get("idempotent_replay")),
                               ledger_verified=res.status=="SAVED" and out.get("business_state")=="SAVED",
                               receipt_verified=res.status=="COMPLETED" and bool(out.get("audit_sha256")),
                               **readback_evidence(out)),
                          deltas, getattr(team,"picture",None))
    tokens = sum(e.get("tokens") or 0 for e in team.events if e.get("step")!="desktop_recognition") if team else 0
    tokens += sum(e.get("tokens") or 0 for e in step_timeline if e.get("step")=="desktop_recognition")
    out["dry_run_dialog_cancel"]=req.dry_run_dialog_cancel
    if desktop_flow.bound_plan.get():
        out["workflow_plan"] = desktop_flow.bound_plan.get()
    metadata.update(root_run_id=out.get("root_run_id") or execution.root_run_id,
                    action_id=out.get("action_id") or execution.action_id)
    reference = out.get("business_id") or reference
    pending_context = out.pop("approval_context", {})
    out.update(business_id=reference, idempotency_key=f"DSK-{res.run_id}", save_verified=res.status in {"COMPLETED","SAVED"})
    for change in deltas:
        msg = ("联动字段已核实" if change["kind"]=="dependent_inputs" else
               "仅新增本次录入的只读明细" if change["safe"] else "界面变化需核实")
        step_timeline.append(dict(step="desktop_delta",status=change["kind"],
            detail=f"{msg} · 新增 {change['added']} · 消失 {change['removed']} · 属性变化 {change['changed']}"
                   f" · 值变化 {change.get('value_changes',0)}"))
    out["step_timeline"] = step_timeline
    out["token_used"] = tokens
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
                    "standalone_steps":agent.standalone_steps,
                    "save_with_receipt":req.save_with_receipt,
                    "auto_save":req.auto_save,
                    "dismiss_save_notice":req.dismiss_save_notice,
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
                "token_used": tokens,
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
            "review_action_id": out.get("review_action_id", ""),
            "review_unread": out.get("review_unread", []),
            "save_attempted": out.get("save_attempted", False),
            "dry_run_dialog_cancel": req.dry_run_dialog_cancel,
            "readback_verified": res.readback_verified,
            "menu_command_executed": res.menu_command_executed,
            "button_clicked": res.button_clicked,
            "next_window": out.get("next_window",""),
            "active_page": out.get("active_page",""),
            "step_timeline": step_timeline,
            "suggestions": suggestions,
            "latency_ms": res.total_ms,
            "token_used": tokens,
            "audit_sha256": res.audit_sha256,
            **svc.audit_fields(out),
        },
    )
    await publish_desktop_result(out, f"DSK-{res.run_id}")
    return out


async def publish_desktop_result(out: Dict[str, Any], key: str, *, resumed: bool = False) -> None:
    status = out["status"]
    event_type = {
        "COMPLETED": "run_completed", "SAVED":"run_completed", "FAILED": "run_failed", "INPUT_UNVERIFIED": "run_failed",
    }.get(status, "run_unverified")
    event = {
        "run_id": out["run_id"],
        "root_run_id": out.get("root_run_id") or out["run_id"],
        "business_id": out.get("business_id", ""),
        "save_verified": out.get("save_verified", False),
        "button_clicked": out.get("button_clicked", ""),
        "field_observations": out.get("field_observations", []),
        "review_action_id": out.get("review_action_id", ""),
        "review_unread": out.get("review_unread", []),
        "save_attempted": out.get("save_attempted", False),
        "dry_run_dialog_cancel": out.get("dry_run_dialog_cancel", False),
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
