"""Mount the pilot only in an explicit isolated BeeBridge developer process."""
import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from apps.ops_console.backend.routers import plans
from packages.swarm_agents.business_pilot import BusinessPilot

_LABELS={
    "reference":("业务编号","Reference"),"description":("品名","Description"),
    "item":("物料","Item"),"price":("单价","Price"),"quantity":("入库数量","Inbound quantity"),
    "serial":("序列号","Serial"),"location":("库位","Location"),
    "customer":("客户名称","Customer"),"kind":("客户类型","Category"),
    "first":("名字","First name"),"last":("姓氏","Last name"),"hire":("入职日期","Hire date"),
    "health":("模拟健康险","Test health plan"),"life":("模拟寿险","Test life cover"),
    "vacation":("假期天数","Vacation days"),"salary":("模拟年薪","Test annual salary"),
    "clams":("蛤蜊份数","Clams"),"crab_cake":("蟹饼份数","Crab cakes"),
    "cash":("模拟收款","Simulated tender"),
}


class Draft(plans.Strict):
    values: dict[str,str]=Field(min_length=1,max_length=16)


class Confirmation(Draft):
    token: str=Field(pattern=r"^[0-9a-f]{64}$")
    confirmed: bool


def exercise_router(api, owner, pilot):
    def permitted():
        if api._is_public_demo_mode() or api.RUNTIME_DIR.resolve()!=pilot.directory or not api.load_user_settings(api.RUNTIME_DIR).developer_mode:
            raise HTTPException(403,"Isolated developer trial required")

    router=APIRouter(prefix="/api/business-pilot",dependencies=[Depends(api.require_console_auth),
                       Depends(permitted),Depends(plans._unique_json)])

    async def call(fn,*args):
        try:
            return await asyncio.shield(asyncio.get_running_loop().run_in_executor(owner,fn,*args))
        except Exception as exc:
            raise HTTPException(409,detail=dict(error_code="REVIEW_REQUIRED",
                message="范围已变化或记录无法确认。请检查原单，勿再次提交。",
                en="Scope changed or record uncertain. Check the original and do not resend.")) from None

    @router.get("")
    def description():
        t=pilot.target
        return dict(tag=t.tag,version=t.version,title=t.title,
                    fields=[dict(key=k,label=_LABELS[k][0],en=_LABELS[k][1],value=v) for k,v in t.sample.items()])

    @router.post("/preview")
    async def preview(request:Draft):
        return await call(pilot.preview,request.values)

    @router.post("/execute")
    async def execute(request:Confirmation):
        return await call(pilot.execute,request.values,request.token,request.confirmed)

    return router


@contextmanager
def installed(api,make):
    root=Path.cwd().resolve()
    if (root.name!="src" or (root/".git").exists() or
            api.RUNTIME_DIR.resolve()!=root/"apps/ops_console/backend/.runtime" or
            not os.environ.get("QA_DESKTOP","").startswith("BridgeLegacy_")
            or (root/".env").read_bytes()!=(root/".env.example").read_bytes()):
        raise RuntimeError("This host requires a new isolated export")
    with ThreadPoolExecutor(1,thread_name_prefix="business-pilot") as owner:
        target=owner.submit(make).result()
        try:
            pilot=BusinessPilot(api.RUNTIME_DIR,target,api.LEDGER,
                                lambda:api.load_user_settings(api.RUNTIME_DIR).high_amount_threshold)
            api.app.include_router(exercise_router(api,owner,pilot))
            yield owner,pilot
        finally:
            owner.submit(target.close).result()
