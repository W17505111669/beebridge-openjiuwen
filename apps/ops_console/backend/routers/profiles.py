"""异构老系统 TargetSystemProfile 查询、自动探测、凭据托管与热导入路由。"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import re
import shutil
from typing import Any, Dict, List
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from apps.ops_console.backend import execution_service as svc
from apps.ops_console.backend.api import (
    ProfileImportRequest,
    require_console_auth,
    require_demo_or_console_auth,
)
from packages.openjiuwen_legacy_mcp.ai_discovery_enhancer import enhance_web_profile_with_vlm
from packages.openjiuwen_legacy_mcp.mcp_server import LegacyMCPServer
from packages.openjiuwen_legacy_mcp.profile_generator import discover_profile_with_preview
from packages.openjiuwen_legacy_mcp.profile_tools import trigger_body, web_directory
from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile
from packages.openjiuwen_legacy_mcp.user_settings import resolve_effective_browser_options
from packages.twin_sandbox.profiles import (
    delete_target_profile,
    generate_mcp_tool_schema,
    list_target_profiles,
    register_target_profile,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["profiles"])
_profile_lock = asyncio.Lock()

_MAX_STAGE_FILES = 20
_MAX_STAGE_TOTAL_BYTES = 50 * 1024 * 1024
_STAGE_CHUNK_BYTES = 1024 * 1024
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff]")


def _sanitize_upload_filename(raw_name: str, seen: set[str]) -> str:
    base = Path(raw_name or "upload.bin").name
    cleaned = _SAFE_FILENAME_RE.sub("_", base)
    if not cleaned or cleaned in {".", ".."}:
        cleaned = "upload.bin"
    candidate = cleaned
    stem = Path(cleaned).stem or "upload"
    suffix = Path(cleaned).suffix
    counter = 2
    while candidate in seen:
        candidate = f"{stem}_{counter}{suffix}"
        counter += 1
    seen.add(candidate)
    return candidate


def _write_staged_file(dest: Path, data: bytes) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return str(dest.resolve())


def _cleanup_stage_dir(stage_dir: Path) -> None:
    if not stage_dir.exists():
        return
    try:
        shutil.rmtree(stage_dir)
    except OSError as exc:
        logger.debug("Failed to clean up staging directory %s: %s", stage_dir, exc)


def _api() -> Any:
    from apps.ops_console.backend import api as ops_api

    return ops_api


class ProfileDiscoverRequest(BaseModel):
    url: str
    purpose: str = "custom_form_entry"
    profile_id: str = ""
    display_name: str = ""
    login_url: str = ""
    username: str = ""
    password: str = ""
    list_path: str = ""
    capture_screenshot: bool = True
    enable_ai_enhance: bool = True
    refresh_registered: bool = False


class ProfileCredentialsRequest(BaseModel):
    username: str = ""
    password: str = Field(..., min_length=1)


def profile_handler(spec: dict):
    async def handle(args: dict) -> dict:
        req = _api().MCPTriggerRequest(**trigger_body(spec, args))
        return await svc._run_trigger_via_engine(req)

    return handle


def build_profile_server(profiles: list[TargetSystemProfile]) -> LegacyMCPServer:
    server = LegacyMCPServer()
    by_id = {p.profile_id: p for p in profiles}
    directory = web_directory({
        "profiles": [p.model_dump() for p in profiles],
        "mcp_tools": [generate_mcp_tool_schema(p) for p in profiles],
    })
    for spec in directory.values():
        server.register_profile_tool(by_id[spec["skill_id"]], handler=profile_handler(spec))
    return server


async def _save_profile(prof: TargetSystemProfile) -> dict:
    if prof.reconcile_mode == "ui_table" and not prof.is_builtin_demo:
        from packages.openjiuwen_legacy_mcp.ui_profile_adapter import _known_ledger_columns
        try:
            valid = bool(prof.list_path.strip()) and _known_ledger_columns(prof, prof.list_columns)
        except ValueError:
            valid = False
        if not valid:
            raise HTTPException(422, detail={"error_code":"INVALID_LEDGER_MAPPING",
                "message":"请填写台账路径并核对表头，前六列须依次为记录 ID、单号、主体、金额、辅助标识、状态。"})
    if not prof.profile_id.strip() or re.search(r"[/\\:]", prof.profile_id):
        raise HTTPException(422, detail={"error_code": "INVALID_PROFILE", "message": "请填写有效应用 ID"})
    folder = _api().RUNTIME_DIR / "profiles"
    async with _profile_lock:
        current = await asyncio.to_thread(list_target_profiles, folder)
        others = [p for p in current if p.profile_id != prof.profile_id]
        # The same normalization also determines the Windows filename, even for unpublished forms.
        name = prof.profile_id.replace("-", "_").casefold()
        if any(p.profile_id.replace("-", "_").casefold() == name for p in others):
            raise HTTPException(409, detail={
                "error_code": "PROFILE_NAME_CONFLICT", "message": f"工具名冲突：{name}.submit_entry",
            })
        server = build_profile_server([*others, prof])
        await asyncio.to_thread(register_target_profile, prof, persist_dir=folder)
        _api()._RUNTIME_MCP_SERVER = server
        schema = generate_mcp_tool_schema(prof)
        schema["publishable"] = schema["tool_name"] in server.profile_names
        return schema


@router.get("/api/profiles", dependencies=[Depends(require_demo_or_console_auth)])
async def list_profiles_api() -> Dict[str, Any]:
    async with _profile_lock:
        profiles = await asyncio.to_thread(list_target_profiles, _api().RUNTIME_DIR / "profiles")
        server = _api()._RUNTIME_MCP_SERVER
    vault = _api().get_profile_vault()
    schemas = [generate_mcp_tool_schema(p) for p in profiles]
    for schema in schemas:
        schema["publishable"] = schema["tool_name"] in server.profile_names
    templates = {
        p.profile_id: p.model_dump()
        for p in profiles
        if p.profile_id in {"internal-expense-ticket", "legacy-expense-portal"}
    }
    enriched = []
    for p in profiles:
        row = p.model_dump()
        row["credential_configured"] = bool(
            vault.has_secret(f"{p.profile_id}_pwd")
            or p.profile_id in {"dolibarr-erp-sync", "legacy-expense-portal"}
        )
        enriched.append(row)
    return {
        "active_profile_id": _api().EVENT_BUS.active_profile_id,
        "profiles": enriched,
        "mcp_tools": schemas,
        "templates": templates,
        "registered_server_tools": server.list_tools(),
    }


@router.post("/api/profiles/discover", dependencies=[Depends(require_console_auth)])
async def discover_profile_api(req: ProfileDiscoverRequest) -> Dict[str, Any]:
    """用 Playwright 自动访问目标 Web 表单并提取控件、截图与推荐 TargetSystemProfile 草稿。"""
    try:
        TargetSystemProfile._validate_safe_url(req.url, "url", allow_relative=False)
        if req.login_url.strip():
            TargetSystemProfile._validate_safe_url(req.login_url, "login_url", allow_relative=False)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "INVALID_TARGET_URL", "message": str(exc)},
        ) from exc

    login = None
    if req.refresh_registered:
        if not req.profile_id or req.login_url or req.username or req.password:
            raise HTTPException(422, detail="重新识别只能使用原应用的登录配置。")
        profiles = await asyncio.to_thread(list_target_profiles, _api().RUNTIME_DIR / "profiles")
        saved = next((item for item in profiles if item.profile_id == req.profile_id), None)
        if not saved or req.url != saved.base_url + saved.entry_path:
            raise HTTPException(409, detail="应用或表单地址已变化，请刷新应用目录。")
        if saved.requires_auth or saved.login_path:
            from packages.openjiuwen_legacy_mcp.ui_profile_adapter import login_profile_page
            vault = _api().get_profile_vault()
            handle = vault.get_handle(f"{saved.profile_id}_pwd")
            if not saved.login_path or not handle or not saved.login_username:
                raise HTTPException(409, detail="请先在应用目录核对登录页并保存登录凭据。")

            async def login(page):
                await login_profile_page(page, saved, saved.base_url, vault, handle)

    try:
        browser_opts = await asyncio.to_thread(
            resolve_effective_browser_options,
            _api().RUNTIME_DIR,
            default_headless=_api()._CFG.playwright_headless,
        )
        profile, elements, screenshot_b64 = await discover_profile_with_preview(
            req.url.strip(),
            purpose=req.purpose.strip() or "custom_form_entry",
            profile_id=req.profile_id.strip(),
            display_name=req.display_name.strip(),
            login_url=req.login_url.strip(),
            username=req.username.strip(),
            password=req.password,
            list_path=req.list_path.strip(),
            headless=_api()._CFG.playwright_headless,
            capture_screenshot=req.capture_screenshot,
            browser_channel=str(browser_opts.get("browser_channel") or ""),
            registered_login=login,
            require_entry=req.refresh_registered,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "INVALID_TARGET_URL", "message": str(exc)},
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail={"error_code": "WEB_DISCOVERY_FAILED", "message": str(exc)},
        ) from exc

    if req.enable_ai_enhance and not req.refresh_registered:
        try:
            profile, _enhance_meta = await enhance_web_profile_with_vlm(
                profile,
                screenshot_b64,
                elements,
                runtime_dir=_api().RUNTIME_DIR,
                vault=_api().get_profile_vault(),
            )
        except Exception as exc:
            logger.warning("Web profile VLM enhancement failed (continuing with heuristic draft): %s", exc)

    if screenshot_b64:
        _api().EVENT_BUS.set_profile_screenshots(
            profile.profile_id,
            prod_b64=screenshot_b64,
            runtime_dir=_api().RUNTIME_DIR,
        )

    return {
        "status": "DISCOVERED",
        "profile": profile.model_dump(),
        "elements": elements,
        "elements_count": len(elements),
        "screenshot_b64": screenshot_b64,
        "ai_enhancement": profile.ai_enhancement,
        "skipped_fields": profile.skipped_fields,
        "mcp_tool_schema": generate_mcp_tool_schema(profile),
    }


@router.post("/api/files/stage", dependencies=[Depends(require_console_auth)])
async def stage_upload_files_api(files: List[UploadFile] = File(...)) -> Dict[str, Any]:
    """将浏览器上传的文件暂存至受控运行时目录，返回本机绝对路径供 Playwright set_input_files 使用。"""
    if not files:
        for upload in files:
            await upload.close()
        raise HTTPException(
            status_code=422,
            detail={"error_code": "NO_FILES_PROVIDED", "message": "At least one file is required"},
        )
    if len(files) > _MAX_STAGE_FILES:
        for upload in files:
            await upload.close()
        raise HTTPException(
            status_code=422,
            detail={
                "error_code": "TOO_MANY_FILES",
                "message": f"At most {_MAX_STAGE_FILES} files may be staged per request",
            },
        )

    stage_dir = (_api().RUNTIME_DIR / "staged_uploads" / uuid.uuid4().hex[:12]).resolve()
    saved_paths: List[str] = []
    saved_names: List[str] = []
    seen_names: set[str] = set()
    total_bytes = 0

    try:
        for upload in files:
            try:
                safe_name = _sanitize_upload_filename(upload.filename or "upload.bin", seen_names)
                buf = bytearray()
                while True:
                    chunk = await upload.read(_STAGE_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > _MAX_STAGE_TOTAL_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail={
                                "error_code": "UPLOAD_TOO_LARGE",
                                "message": "Total staged upload size exceeds 50MB limit",
                            },
                        )
                    buf.extend(chunk)
                dest = (stage_dir / safe_name).resolve()
                if dest.parent != stage_dir:
                    raise HTTPException(
                        status_code=422,
                        detail={"error_code": "INVALID_FILENAME", "message": f"Invalid filename: {safe_name!r}"},
                    )
                resolved_path = await asyncio.to_thread(_write_staged_file, dest, bytes(buf))
                saved_paths.append(resolved_path)
                saved_names.append(safe_name)
            finally:
                await upload.close()
    except Exception:
        await asyncio.to_thread(_cleanup_stage_dir, stage_dir)
        raise

    return {"ok": True, "paths": saved_paths, "filenames": saved_names}


@router.post("/api/profiles/import", dependencies=[Depends(require_console_auth)])
async def import_profile_api(req: ProfileImportRequest) -> Dict[str, Any]:
    """校验并热注册新的老系统 JSON Profile 到 FastMCP 工具目录。"""
    try:
        if req.raw_json:
            prof_dict = json.loads(req.raw_json)
        elif req.profile:
            prof_dict = dict(req.profile)
        elif req.template_id:
            prof_dict = svc._resolve_profile_sync(req.template_id).model_dump()
        else:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "EMPTY_PROFILE", "message": "Provide profile, raw_json, or template_id"},
            )
        prof = TargetSystemProfile.model_validate(prof_dict)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail={"error_code": "INVALID_PROFILE", "message": str(exc)}) from exc

    schema = await _save_profile(prof)
    await _api().EVENT_BUS.publish(
        "profile_imported",
        {"profile_id": prof.profile_id, "display_name": prof.display_name, "mcp_tool_schema": schema},
    )
    return {
        "status": "REGISTERED",
        "profile": prof.model_dump(),
        "mcp_tool_schema": schema,
        "total_tools": len(_api()._RUNTIME_MCP_SERVER.list_tools()),
    }


@router.put("/api/profiles/{profile_id}", dependencies=[Depends(require_console_auth)])
async def update_profile_api(profile_id: str, profile_body: Dict[str, Any]) -> Dict[str, Any]:
    """更新现有 Web Profile 并热刷新 FastMCP 工具契约。"""
    body = dict(profile_body)
    body["profile_id"] = profile_id
    try:
        prof = TargetSystemProfile.model_validate(body)
    except Exception as exc:
        raise HTTPException(status_code=422, detail={"error_code": "INVALID_PROFILE", "message": str(exc)}) from exc
    schema = await _save_profile(prof)
    await _api().EVENT_BUS.publish(
        "profile_imported",
        {"profile_id": prof.profile_id, "display_name": prof.display_name, "mcp_tool_schema": schema},
    )
    return {"status": "UPDATED", "profile": prof.model_dump(), "mcp_tool_schema": schema}


@router.delete("/api/profiles/{profile_id}", dependencies=[Depends(require_console_auth)])
async def delete_profile_api(profile_id: str) -> Dict[str, Any]:
    """删除用户自定义的 Web Profile（内置示范系统受保护）。"""
    folder = _api().RUNTIME_DIR / "profiles"
    async with _profile_lock:
        current = await asyncio.to_thread(list_target_profiles, folder)
        others = [p for p in current if p.profile_id != profile_id]
        if len(others) == len(current):
            raise HTTPException(404, detail={"error_code": "PROFILE_NOT_FOUND", "message": f"Unknown profile: {profile_id}"})
        server = build_profile_server(others)
        try:
            await asyncio.to_thread(delete_target_profile, profile_id, persist_dir=folder)
        except ValueError as exc:
            raise HTTPException(400, detail={"error_code": "BUILTIN_PROTECTED", "message": str(exc)}) from exc
        _api()._RUNTIME_MCP_SERVER = server
        if _api().EVENT_BUS.active_profile_id == profile_id:
            _api().EVENT_BUS.active_profile_id = ""
    vault = _api().get_profile_vault()
    vault.delete_secret(f"{profile_id}_pwd")
    return {"status": "DELETED", "profile_id": profile_id}


@router.post("/api/profiles/{profile_id}/credentials", dependencies=[Depends(require_console_auth)])
async def store_profile_credentials_api(profile_id: str, req: ProfileCredentialsRequest) -> Dict[str, Any]:
    """加密保存目标应用登录凭据至 Fernet Vault，永不向前端或日志回传明文。"""
    try:
        prof = await asyncio.to_thread(svc._resolve_profile_sync, profile_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail={"error_code": "PROFILE_NOT_FOUND", "message": str(exc)}) from exc

    vault = _api().get_profile_vault()
    ref_key = f"{profile_id}_pwd"
    handle = vault.put_secret(ref_key, req.password)
    updates: Dict[str, Any] = {"requires_auth": True, "credential_ref": ref_key}
    if req.username.strip():
        updates["login_username"] = req.username.strip()
    updated_prof = prof.model_copy(update=updates)
    await _save_profile(updated_prof)
    return {
        "status": "STORED",
        "profile_id": profile_id,
        "configured": True,
        "login_username": updated_prof.login_username,
        "vault_ref": handle.placeholder,
    }
