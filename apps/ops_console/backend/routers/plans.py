"""D1.4. Plan metadata never grants write authority. Only published plans enter a pilot."""
from __future__ import annotations

from contextlib import contextmanager
import json
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from filelock import Timeout
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from apps.ops_console.backend import api
from apps.ops_console.backend.routers import order_batches
from packages.openjiuwen_legacy_mcp import desktop_session, intent, order_sheet, operation_store
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine
from packages.swarm_agents import order_batch, plan_rules as rules
from packages.swarm_agents.plan_library import Library, PlanError, fence, previews
from packages.twin_sandbox.profiles import list_desktop_profiles


async def _unique_json(request: Request):
    if request.method != "POST" or request.url.path.endswith("/order-preview"):
        return

    def unique(items):
        if len(dict(items)) != len(items):
            raise ValueError()
        return dict(items)

    body=await request.body()
    if len(body) > 196608:
        raise HTTPException(413, "Workflow request too large")
    try:
        json.loads(body,object_pairs_hook=unique)
    except (ValueError,RecursionError):
        raise HTTPException(422,"Invalid JSON or duplicate keys") from None


router=APIRouter(prefix="/api/plans", tags=["plans"],
                 dependencies=[Depends(api.require_console_auth),Depends(_unique_json)])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True)


class Validate(Strict):
    flow: rules.Flow


class Save(Validate):
    id: str = Field(pattern="^([a-f0-9]{32})?$")
    base: int = Field(ge=0)


class Publish(Strict):
    id: str = Field(pattern="^[a-f0-9]{32}$")
    base: int = Field(ge=1)


class Draft(Strict):
    text: str = Field(min_length=1,max_length=300)


class PublishedRequest(Strict):
    id: str = Field(pattern="^[a-f0-9]{32}$")
    revision: int = Field(ge=1)


class Preview(PublishedRequest):
    values: dict[str,str] = Field(max_length=32)


class Confirm(PublishedRequest):
    token: str = Field(pattern="^[a-f0-9]{64}$")
    confirmed: bool


class Sheet(BaseModel,extra="forbid"):
    id: str = Field(pattern="^[a-f0-9]{32}$")
    revision: int = Field(ge=1)
    worksheet: str = Field(min_length=1,max_length=31)
    header_row: int = Field(ge=1,le=1000)
    include_hidden: Literal["true","false"]


@contextmanager
def errors():
    try:
        yield
    except PlanError as exc:
        raise HTTPException(exc.status,detail=dict(error_code=exc.code,message=exc.zh,en=exc.en)) from exc
    except (OSError,Timeout,ValueError,TypeError,KeyError,operation_store.StoreUnavailable) as exc:
        raise HTTPException(503,detail=dict(error_code="PLAN_UNAVAILABLE",
            message="无法完整读取流程或登记，请保留现场并核对。",en="Unable to verify storage. Check the current record.")) from exc


def changed():
    raise PlanError("TARGET_CHANGED","目标、策略或输入已变化，请重新检查。","Target, policy or input changed. Preview again.")


def _templates(profile):
    if not profile or profile.executable_name.casefold()!="formlabpro.exe":
        return []
    labels={c.control_name for c in profile.controls}
    shapes={"shipping":{"发运单号","收货人","收货地","登记承运商","保存发运单"},
            "inventory":{"盘点单号","仓库","保存盘点"},
            "contract":{"合同编号","客户名称","联系人","交付方式","下一页","保存"},
            "payment":{"付款单号","收款单位","提交复核"}}
    matches=[kind for kind,names in shapes.items() if names<=labels]
    return matches if len(matches)==1 else []


def _target(flow):
    if flow.target != "qa-orders":
        raise PlanError("INVALID_TARGET","只支持已登记的本机订单试点。","Select a registered local order pilot.",422)
    target=order_batches.resolve_target(flow.target)
    if not target:
        changed()
    return target


def binding(flow):
    if not flow.target:
        return ""
    if flow.target=="dispatch-lab":
        from . import transfers
        return transfers.binding(flow)
    if flow.template=="orders":
        target=_target(flow)
        scope=[target.tenant,target.target,target.skill_version,order_batch.PLAN,order_sheet.TEMPLATE_VERSION]
    else:
        profile=desktop_session.registered_profile(api.get_desktop_profiles_dir(),flow.target)
        if flow.template not in _templates(profile) or profile.profile_id!=flow.target:
            changed()
        scope=profile.model_dump(mode="json")
    return intent.digest(["d1.4",flow.template,scope])


def _validate(flow):
    check=rules.validate(flow)
    if flow.target:
        try:
            binding(flow)
        except PlanError as exc:
            check["ok"]=False
            check["issues"].append(dict(node="",code="target_unavailable",message=exc.zh,en=exc.en))
    return check


@router.get("/catalog")
def catalog():
    from . import transfers
    with errors():
        targets=[dict(id=p.profile_id,label=p.display_name,templates=allowed)
                 for p in list_desktop_profiles(api.get_desktop_profiles_dir()) if (allowed:=_templates(p))]
        if order_batches.resolve_target("qa-orders"):
            targets.append(dict(id="qa-orders",label="qa-orders",templates=["orders"]))
        targets=[t for t in targets if t["id"]!="dispatch-lab"]
        if transfers.adapter():
            targets.append(dict(id="dispatch-lab",label="发运工作台 B · 隔离练习",templates=["shipping"]))
        return dict(**rules.catalog(),targets=targets)


@router.get("")
def index():
    with errors():
        return {"items":Library(api.RUNTIME_DIR).list()}


@router.post("/draft")
def draft(body: Draft):
    with errors():
        try:
            flow=rules.draft_from_text(body.text)
        except ValueError as exc:
            raise PlanError("UNSUPPORTED_INTENT","未识别安全模板，请手动选择。",
                            "No safe match. Choose a template manually.",422) from exc
        return dict(flow=flow.model_dump(),**_validate(flow))


@router.post("/validate")
def validate(body: Validate):
    with errors():
        return _validate(body.flow)


@router.post("/save")
def save(body: Save):
    with errors():
        try:
            skill=binding(body.flow)
        except PlanError:
            skill=""
        return Library(api.RUNTIME_DIR).save(body.id,body.base,body.flow,skill)


@router.post("/publish")
def publish(body: Publish):
    with errors():
        return Library(api.RUNTIME_DIR).publish(body.id,body.base,binding)


def _current(request,confirmation=False):
    library=Library(api.RUNTIME_DIR)
    with library.guard():
        plan=library.current(request.id,request.revision,binding)
        if confirmation:
            return plan,previews.take(library.root,plan,request.token)
        return plan


def _threshold():
    return api.load_user_settings(api.RUNTIME_DIR).high_amount_threshold


def _freeze(plan,context):
    library=Library(api.RUNTIME_DIR)
    with library.guard():
        if library.current(plan.key,plan.revision,binding)!=plan:
            changed()
        return previews.put(library.root,plan,context)


def _inspect_order(plan, preview):
    target=_target(plan.flow)
    live=target.identify()
    if not isinstance(live,str) or not live.strip():
        changed()
    version=intent.digest([target.tenant,target.target,target.skill_version,live])
    frozen = dict(preview["workflow_plan"], instance=version)
    inspected=order_batches.service().inspect_preview(dict(
        preview, workflow_plan=frozen, preview_id=intent.digest([preview["preview_id"], frozen])),
        bound_target=target)
    current=_target(plan.flow)
    if (target.identify()!=live or (current is not target and current.identify()!=live)
            or binding(plan.flow)!=plan.skill_version):
        changed()
    return inspected,version


def _order_preview(options,content):
    with errors():
        plan=_current(options)
        flow=plan.flow
        if flow.template!="orders":
            changed()
        threshold=_threshold()
        try:
            raw=order_sheet.preview_sheet(content,worksheet=options.worksheet,target=flow.target,
                mapping=flow.input_mapping,header_row=options.header_row,
                include_hidden=options.include_hidden=="true",policy=PolicyEngine(threshold))
        except order_sheet.SheetLimit as exc:
            raise PlanError("SHEET_LIMIT",str(exc),"Worksheet exceeds the size limit.",413) from exc
        except order_sheet.SheetError as exc:
            raise PlanError("BAD_SHEET",str(exc),"Review the workbook, sheet, headers and column mapping.",422) from exc
        if not 1<=len(raw["rows"])<=flow.max_rows:
            raise PlanError("ROW_LIMIT","行数不在发布范围内，请重新分批。",
                            "Row count outside the published limit. Split the file and preview again.",422)
        raw["workflow_plan"]=dict(plan.ref(), epoch=plan.epoch, policy=intent.digest(threshold))
        order,instance=_inspect_order(plan,raw)
        allowed=not order.get("target_unavailable") and any(
            row["suggestion"] in ("READY","NEEDS_APPROVAL") for row in raw["rows"])
        token=_freeze(plan,dict(raw=raw,instance=instance,threshold=threshold,
                               snapshot=intent.digest(order))) if allowed else ""
        return dict(allowed=allowed,token=token,steps=[],order=order,plan_version=plan.plan_version,
                    reason="" if allowed else "没有可启动的行或目标查询不完整。",
                    en="" if allowed else "No eligible rows or incomplete target lookup.")


@router.post("/order-preview")
async def order_preview(request: Request):
    options,content=await order_batches.read_upload(request,Sheet)
    return await run_in_threadpool(_order_preview,options,content)


@router.post("/preview")
async def preview(body: Preview):
    from . import plan_desktop

    with errors():
        plan=await run_in_threadpool(_current,body)
        if plan.flow.target=="dispatch-lab":
            changed()
        if plan.flow.template=="orders":
            raise PlanError("FILE_REQUIRED","请先上传订单表。","Upload the order workbook first.",422)
        if plan.flow.template=="payment":
            return dict(token="",allowed=False,steps=[],plan_version=plan.plan_version,
                        reason="付款只可转人工核对。没有发出任何操作。",
                        en="Manual payment review only. No actions were dispatched.")
        threshold=_threshold()
        response,context=await plan_desktop.preview(plan,body.values,threshold)
        if context:
            response["token"]=await run_in_threadpool(_freeze,plan,context)
        return response


def _start(plan,context):
    order,instance=_inspect_order(plan,context["raw"])
    if (instance!=context["instance"] or intent.digest(order)!=context["snapshot"]
            or context["threshold"]!=_threshold()):
        changed()
    with fence(api.RUNTIME_DIR,order["workflow_plan"]), order_batches.translate_errors():
        service=order_batches.service()
        batch,created=service.start(order["preview_id"],confirmed_plan=order)
        return batch,created,service


@router.post("/run")
async def run(body: Confirm, background: BackgroundTasks):
    with errors():
        if body.confirmed is not True:
            raise PlanError("CONFIRM_REQUIRED","请核对预览并确认。","Review and explicitly confirm the preview.",422)
        plan,context=await run_in_threadpool(_current,body,True)
        if plan.flow.target=="dispatch-lab":
            changed()
        if _threshold()!=context["threshold"]:
            changed()
        if plan.flow.template=="orders":
            batch,created,service=await run_in_threadpool(_start,plan,context)
            if created:
                background.add_task(service.run,batch["batch_id"])
            return dict(kind="orders",plan_version=plan.plan_version,batch=batch)
        if plan.flow.template=="payment":
            changed()
        from . import plan_desktop
        report=await plan_desktop.run(plan,context)
        return dict(kind="desktop",plan_version=plan.plan_version,report=report)
