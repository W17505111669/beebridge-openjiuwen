"""异构老系统 TargetSystemProfile 查询与热导入路由。"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from apps.ops_console.backend import execution_service as svc
from apps.ops_console.backend.api import (
    ProfileImportRequest,
    require_console_auth,
    require_demo_or_console_auth,
)
from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile
from packages.twin_sandbox.profiles import (
    generate_mcp_tool_schema,
    list_target_profiles,
    register_target_profile,
)

router = APIRouter(tags=["profiles"])


def _api() -> Any:
    from apps.ops_console.backend import api as ops_api

    return ops_api


@router.get("/api/profiles", dependencies=[Depends(require_demo_or_console_auth)])
async def list_profiles_api() -> Dict[str, Any]:
    profiles = await asyncio.to_thread(list_target_profiles, _api().RUNTIME_DIR / "profiles")
    schemas = [generate_mcp_tool_schema(p) for p in profiles]
    templates = {
        p.profile_id: p.model_dump()
        for p in profiles
        if p.profile_id in {"internal-expense-ticket", "legacy-expense-portal"}
    }
    return {
        "active_profile_id": _api().EVENT_BUS.active_profile_id,
        "profiles": [p.model_dump() for p in profiles],
        "mcp_tools": schemas,
        "templates": templates,
        "registered_server_tools": _api()._RUNTIME_MCP_SERVER.list_tools(),
    }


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
            raise HTTPException(status_code=422, detail={"error_code": "EMPTY_PROFILE", "message": "Provide profile, raw_json, or template_id"})
        prof = TargetSystemProfile.model_validate(prof_dict)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail={"error_code": "INVALID_PROFILE", "message": str(exc)}) from exc

    saved = await asyncio.to_thread(register_target_profile, prof, persist_dir=_api().RUNTIME_DIR / "profiles")
    schema = _api()._RUNTIME_MCP_SERVER.register_profile_tool(saved)
    await _api().EVENT_BUS.publish("profile_imported", {"profile_id": saved.profile_id, "display_name": saved.display_name, "mcp_tool_schema": schema})
    return {
        "status": "REGISTERED",
        "profile": saved.model_dump(),
        "mcp_tool_schema": schema,
        "total_tools": len(_api()._RUNTIME_MCP_SERVER.list_tools()),
    }


