"""Authenticated desktop inspection, mapping and fill-only operations."""
from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from apps.ops_console.backend import api, execution_service
from packages.openjiuwen_legacy_mcp import desktop_session, desktop_target, operation_store
from packages.openjiuwen_legacy_mcp.binding_window import BindingWindow
from packages.openjiuwen_legacy_mcp.field_binding import Refused
from packages.openjiuwen_legacy_mcp.fill_handoff import FillService

router = APIRouter(prefix="/api/desktop/bindings", tags=["desktop"],
                   dependencies=[Depends(api.require_console_auth)])
Label = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=80)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Target(Request):
    profile_id: str = Field(min_length=1, max_length=120, pattern=r"^[\w-]+$")
    title_regex: str = Field(min_length=1, max_length=300)


class Revision(Target):
    fingerprint: str = Field(min_length=1, max_length=64)
    version: str = Field(max_length=64)


class Save(Revision):
    mapping: dict[Label,Label] = Field(min_length=1,max_length=500)


class Preview(Revision):
    values: dict[Label,Label] = Field(min_length=1,max_length=100)


class Fill(Preview):
    token: str = Field(min_length=1, max_length=100)


class Check(Request):
    action_id: str = Field(pattern=r"^[a-f0-9]{32}$")


_MESSAGES = {
    "BINDING_CONFLICT": "标定版本或窗口结构已改变，请重新检查。",
    "INVALID_BINDING": "请核对字段、单号及内容格式。",
    "TARGET_CHANGED": "当前窗口、字段或应用与登记不符，请保留现场并重新检查。",
    "RECHECK_REQUIRED": "结果尚未核实，请检查原单记录，勿重复填写。",
    "PREVIEW_EXPIRED": "预览已过期或内容有变，请重新核对。",
    "NOT_ELIGIBLE": "当前窗口未满足仅填条件。",
    "STORE_UNAVAILABLE": "登记或证据不可用，请保留原窗口并检查记录。",
    "POLICY": "安全策略不允许本次仅填操作。",
}


def _invoke(method, request):
    win = None if method == "history" else BindingWindow(api.RUNTIME_DIR, api.get_desktop_profiles_dir())
    service = FillService(api.RUNTIME_DIR, win)
    return getattr(service,method)(**request.model_dump())


async def dispatch(method, request):
    if method in {"preview","fill","history","check"}:
        await execution_service.ensure_operation_store()
    try:
        # Keep the lease until the worker actually finishes, even on disconnect.
        async def locked():
            with desktop_session.exclusive(api.RUNTIME_DIR):
                return await asyncio.to_thread(_invoke, method, request)
        return await asyncio.shield(locked())
    except desktop_target.WindowRefused as exc:
        raise HTTPException(409,detail=dict(error_code=exc.status,message=str(exc))) from exc
    except Refused as exc:
        raise HTTPException(409,detail=dict(error_code=exc.code,message=_MESSAGES[exc.code])) from exc
    except (OSError, ValueError, operation_store.StoreUnavailable) as exc:
        raise HTTPException(503,detail=dict(error_code="STORE_UNAVAILABLE",message=_MESSAGES["STORE_UNAVAILABLE"])) from exc
    except Exception as exc:
        raise HTTPException(409,detail=dict(error_code="RECHECK_REQUIRED",message=_MESSAGES["RECHECK_REQUIRED"])) from exc


@router.post("/inspect")
async def inspect(req: Target):
    return await dispatch("inspect", req)


@router.post("/save")
async def save(req: Save):
    return await dispatch("save", req)


@router.post("/preview")
async def preview(req: Preview):
    return await dispatch("preview", req)


@router.post("/fill")
async def fill(req: Fill):
    return await dispatch("fill", req)


@router.post("/history")
async def history(req: Request):
    return await dispatch("history", req)


@router.post("/check")
async def check(req: Check):
    return await dispatch("check", req)
