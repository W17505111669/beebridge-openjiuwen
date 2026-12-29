"""Authenticated one-way shipments. The isolated adapter is never chosen by HTTP."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter,BackgroundTasks,Depends,HTTPException,Request,Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from apps.ops_console.backend import api
from packages.openjiuwen_legacy_mcp import intent
from packages.swarm_agents import source_mapping as source, plan_rules
from packages.swarm_agents.plan_library import Library,Previews,PlanError
from packages.swarm_agents.transfer_batch import Transfer,Batches,refuse
from . import plans,order_batches


async def unique(request:Request):
    if request.url.path!="/api/transfers/excel":
        await plans._unique_json(request)


router=APIRouter(prefix="/api/transfers",tags=["transfers"],
                 dependencies=[Depends(api.require_console_auth),Depends(unique)])
_lab=None
_root=None
_previews=Previews()


def install(root,lab):
    global _lab,_root,_previews
    _root=root.resolve()
    _lab=lab
    _previews=Previews()


def uninstall():
    install(api.RUNTIME_DIR,None)


def adapter():
    if _root==api.RUNTIME_DIR.resolve() and not api._is_public_demo_mode():
        return _lab
    return None


def binding(flow):
    lab=adapter()
    if not lab or flow.template!="shipping" or flow.target!=source.TARGET:
        refuse("TARGET_CHANGED")
    return intent.digest(["D1.6",source.TARGET,lab.application,lab.version,plan_rules.catalog()["actions"]])


def service():
    lab=adapter()
    if not lab:
        refuse("UNAVAILABLE")
    def resolve(data):
        if adapter() is not lab:
            refuse("TARGET_CHANGED")
        return binding(plan_rules.Flow.model_validate(data))
    return Transfer(api.RUNTIME_DIR,lab,api.LEDGER,plans._threshold,resolve)


@contextmanager
def errors():
    with plans.errors():
        try:
            yield
        except (PlanError,HTTPException):
            raise
        except Exception:
            refuse("UNAVAILABLE")


Mode=Literal["fill","submit"]


class Preview(plans.PublishedRequest):
    source: Literal["manual","desktop","web"]
    mode: Mode
    values: dict[str,str] | None = None
    all_rows: bool=False


class Excel(BaseModel,extra="forbid"):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    revision: int = Field(ge=1)
    mode: Mode
    worksheet: str = Field(default="发运",min_length=1,max_length=31)
    include_hidden: Literal["true","false"]="false"


class Action(plans.Strict):
    pass


def _preview(body,content=None):
    with errors():
        svc=service()
        plan=plans._current(body)
        binding(plan.flow)
        with svc.gate:
            inputs=(source.capture(svc.lab,body) if content is None else
                    source.excel(content,body.worksheet,plan.flow.input_mapping,body.include_hidden=="true"))
            data,out=svc.prepare(plan,inputs,body.mode)
            if out["allowed"]:
                lib=Library(api.RUNTIME_DIR)
                with lib.guard():
                    if lib.current(body.id,body.revision,binding)!=plan:
                        refuse("PLAN_CHANGED")
                    out["token"]=_previews.put(lib.root,plan,data)
            return out


@router.post("/preview")
def preview(body:Preview):
    return _preview(body)


@router.post("/excel")
async def excel(request:Request):
    options,content=await order_batches.read_upload(request,Excel)
    return await run_in_threadpool(_preview,options,content)


@router.post("/run")
def run(body:plans.Confirm,background:BackgroundTasks):
    with errors():
        if not body.confirmed:
            refuse("PENDING")
        svc=service()
        lib=Library(api.RUNTIME_DIR)
        with lib.guard():
            plan=lib.current(body.id,body.revision,binding)
            data=_previews.take(lib.root,plan,body.token)
        created=svc.start(data)
        background.add_task(svc.work,created["batch_id"])
        return created


@router.get("")
def index():
    with errors():
        return Batches(api.RUNTIME_DIR).list()


@router.get("/{bid}")
def get(bid:str):
    with errors():
        log=Batches(api.RUNTIME_DIR)
        return log.project(log.read(bid))


@router.post("/{bid}/{operation}")
def act(bid:str,operation:Literal["pause","resume","reconcile"],body:Action,background:BackgroundTasks):
    with errors():
        svc=service()
        if operation=="pause":
            return svc.pause(bid)
        if operation=="reconcile":
            return svc.reconcile(bid)
        batch=svc.resume(bid)
        background.add_task(svc.work,bid)
        return batch


@router.get("/{bid}/export")
def export(bid:str):
    with errors():
        content=source.export_copy(Batches(api.RUNTIME_DIR).read(bid))
        return Response(content,media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition":f'attachment; filename="shipments-{bid}.xlsx"',
                                 "Cache-Control":"no-store"})
