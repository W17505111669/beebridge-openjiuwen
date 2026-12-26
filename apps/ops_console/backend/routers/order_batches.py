"""Console access to the persisted Excel pilot. No user-supplied order payloads."""
from __future__ import annotations

from contextlib import contextmanager
import json
from time import sleep
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, ValidationError, field_validator
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from apps.ops_console.backend import api
from apps.ops_console.backend.api import require_console_auth
from packages.openjiuwen_legacy_mcp import intent, operation_store, order_export
from packages.openjiuwen_legacy_mcp.operation_store import StoreUnavailable
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine
from packages.swarm_agents.order_batch import Conflict, OrderBatchService, OrderTarget
from packages.swarm_agents.runtime import Run

router = APIRouter(tags=["order-batches"])
_auth = [Depends(require_console_auth)]
BASE = "/api/order-batches"


def resolve_target(alias: str) -> OrderTarget | None:
    """Fail closed until an isolated adapter is registered on the server."""
    return None


def export_batch(snapshot: dict) -> str:
    """One independent Runner permit per immutable result file."""
    ref = f"r{snapshot['export_revision']}-{uuid4().hex}.xlsx"
    key = order_export.file_key(snapshot["batch_id"], ref)
    target = order_export.output_dir(api.RUNTIME_DIR)
    run = Run(api.RUNTIME_DIR / "web_requests.db", uuid4().hex)
    digest = intent.digest([key, snapshot])
    if run.claim(key, "EXPORT", digest) is not None:
        raise StoreUnavailable("Export already reserved")
    action = run.current
    try:
        action.authorize([digest, str(target)], run.deadline)
        action.consume()
        target.mkdir(mode=0o700, exist_ok=True)
        checksum = order_export.publish(target / ref, snapshot["rows"], snapshot=snapshot)
    except Exception:
        action.finish({"status": "FAILED"})
        raise
    operation_store.finish(run.db, key, action.action_id, {"file_sha256": checksum}, evidence_ref=checksum)
    return ref


def service():
    return OrderBatchService(
        api.RUNTIME_DIR / "web_requests.db", checkpoint=api.CHECKPOINTER, ledger=api.LEDGER,
        threshold=lambda: api.load_user_settings(api.RUNTIME_DIR).high_amount_threshold,
        resolve=resolve_target, export=export_batch, sleep=sleep,
    )


@contextmanager
def translate_errors():
    try:
        yield
    except KeyError:
        raise HTTPException(404, "未找到指定的预览或批次") from None
    except Conflict as exc:
        raise HTTPException(409, {"error_code": str(exc)}) from None
    except (StoreUnavailable, OSError):
        raise HTTPException(503, "批次登记或导出不可用") from None


class OrderPreviewOptions(BaseModel, extra="forbid"):
    worksheet: str = Field(min_length=1)
    target: str = Field(min_length=1)
    mapping: dict[str, str]
    header_row: int = 1
    include_hidden: Literal["true", "false"] = "false"

    @field_validator("mapping", mode="before")
    @classmethod
    def _mapping(cls, value: str) -> dict:
        def distinct(pairs: list) -> dict:
            fields = dict(pairs)
            if len(fields) != len(pairs):
                raise ValueError("映射字段重复")
            return fields

        try:
            return json.loads(value, object_pairs_hook=distinct)
        except RecursionError:
            raise ValueError("映射格式无效") from None


async def read_upload(request: Request, options_type):
    """Parse both authenticated Excel entry points under the same hard bounds."""
    from packages.openjiuwen_legacy_mcp.order_sheet import MAX_FILE

    async def limited_stream():
        # Bound even chunked requests before the multipart parser can spool large files.
        remaining = MAX_FILE + 64 * 1024
        async for chunk in request.stream():
            remaining -= len(chunk)
            if remaining < 0:
                raise MultiPartException("upload_limit")
            yield chunk

    if request.headers.get("content-type", "").split(";")[0].lower() != "multipart/form-data":
        raise HTTPException(422, "请上传 .xlsx 工作簿")
    try:
        parser = MultiPartParser(request.headers, limited_stream(), max_files=1, max_fields=5, max_part_size=65536)
        form = await parser.parse()
    except MultiPartException as exc:
        if exc.message == "upload_limit":
            raise HTTPException(413, "文件超过 10 MiB") from None
        raise HTTPException(422, "订单上传表单无效") from None
    except ValueError:
        raise HTTPException(422, "订单上传表单无效") from None
    try:
        fields = dict(form)
        upload = fields.pop("file", None)
        if (len(form) != len(form.multi_items()) or not isinstance(upload, UploadFile)
                or not (upload.filename or "").lower().endswith(".xlsx")):
            raise HTTPException(422, "请仅上传一个 .xlsx 工作簿并指定唯一映射")
        options = options_type.model_validate(fields)
        content = await upload.read(MAX_FILE + 1)
    except ValidationError:
        raise HTTPException(422, "工作表、目标账套、列名映射或预览选项无效") from None
    finally:
        await form.close()
    return options, content


@router.post("/api/order-batches/preview", dependencies=[Depends(require_console_auth)])
async def preview_orders(request: Request) -> dict:
    """Authenticated multipart upload. Keep workbooks out of business storage."""
    from packages.openjiuwen_legacy_mcp.order_sheet import SheetError, SheetLimit, preview_sheet
    options, content = await read_upload(request, OrderPreviewOptions)
    try:
        policy = PolicyEngine(api.load_user_settings(api.RUNTIME_DIR).high_amount_threshold)
        preview = await run_in_threadpool(
            preview_sheet, content, worksheet=options.worksheet, target=options.target,
            mapping=options.mapping, header_row=options.header_row,
            include_hidden=options.include_hidden == "true", policy=policy,
        )
        with translate_errors():
            return await run_in_threadpool(service().remember, preview)
    except SheetLimit as exc:
        raise HTTPException(413, str(exc)) from None
    except SheetError as exc:
        raise HTTPException(422, str(exc)) from None


class Start(BaseModel, extra="forbid"):
    preview_id: str = Field(pattern=r"^[0-9a-f]{64}$")


class Action(BaseModel, extra="forbid"):
    revision: int = Field(strict=True, ge=1)


class Resume(Action):
    reason: str = Field(default="", max_length=240)

    @field_validator("reason")
    @classmethod
    def check_reason(cls, text):
        if not text.strip():
            raise ValueError("需要填写恢复原因")
        return text.strip()


class Reconcile(Action):
    source_row: int | None = Field(default=None, strict=True, ge=1)


@router.get(BASE, dependencies=_auth)
def list_batches():
    with translate_errors():
        return service().list_batches()


@router.get(BASE + "/targets", dependencies=_auth)
def list_targets():
    """Expose only the server-injected local test destination. Never contact the ERP here."""
    items = [{"target": "qa-orders", "isolated": True}] if resolve_target("qa-orders") else []
    return {"items": items}


@router.post(BASE, dependencies=_auth)
def start(body: Start, background: BackgroundTasks):
    leader = service()
    with translate_errors():
        snapshot, created = leader.start(body.preview_id)
        if created:
            background.add_task(leader.run, snapshot["batch_id"])
        return snapshot


@router.get(BASE + "/{bid}", dependencies=_auth)
def read(bid: str):
    with translate_errors():
        return service().get(bid)


@router.post(BASE + "/{bid}/pause", dependencies=_auth)
def pause(bid: str, body: Action):
    with translate_errors():
        return service().control(bid, body.revision, "pause")


@router.post(BASE + "/{bid}/cancel", dependencies=_auth)
def cancel(bid: str, body: Action):
    with translate_errors():
        return service().control(bid, body.revision, "cancel")


@router.post(BASE + "/{bid}/resume")
async def resume(bid: str, body: Resume, request: Request, background: BackgroundTasks):
    auth = api.require_approver_auth if body.reason else api.require_console_auth
    role = await auth(x_api_key=request.headers.get("X-API-Key"), authorization=request.headers.get("Authorization"))
    if body.reason and role == "public_demo_approver":
        raise HTTPException(403, "演示用户不能恢复冻结的队列")
    leader = service()
    with translate_errors():
        snapshot = await run_in_threadpool(leader.control, bid, body.revision, "resume", reason=body.reason)
        if snapshot["state"] == "RUNNING":
            background.add_task(leader.run, bid)
        return snapshot


@router.post(BASE + "/{bid}/reconcile", dependencies=_auth)
def reconcile(bid: str, body: Reconcile):
    with translate_errors():
        return service().reconcile(bid, body.revision, body.source_row)


@router.post(BASE + "/{bid}/export", dependencies=_auth)
def export(bid: str, body: Action):
    with translate_errors():
        return service().export_snapshot(bid, body.revision)


@router.get(BASE + "/{bid}/files/{file_ref}", dependencies=_auth)
def download(bid: str, file_ref: str):
    with translate_errors():
        content = order_export.read_export(api.RUNTIME_DIR / "web_requests.db", bid, file_ref)
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{file_ref}"',
                 "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
