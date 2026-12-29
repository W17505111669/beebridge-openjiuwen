"""Excel → registered Windows forms, using the existing desktop runner and approvals."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sys

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from filelock import FileLock, Timeout
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from apps.ops_console.backend import api, execution_service as svc
from . import desktop, order_batches
from packages.openjiuwen_legacy_mcp import desktop_identity, desktop_sheet as sheet, desktop_target, intent
from packages.openjiuwen_legacy_mcp import desktop_combo, desktop_outcome, operation_store
from packages.openjiuwen_legacy_mcp.amounts import APPROVAL_CEILING
from packages.swarm_agents.desktop_batch import Conflict, Queue

log=logging.getLogger(__name__)


def enabled():
    return sys.platform=="win32" and os.getenv("BEEBRIDGE_DESKTOP_BATCHES")=="1" and not api._is_public_demo_mode()


def require_main():
    if not enabled():
        raise HTTPException(403,"请在本机主工作台打开 Excel 桌面填报。")


router=APIRouter(prefix="/api/desktop-batches",tags=["desktop-batches"],
                 dependencies=[Depends(api.require_console_auth),Depends(require_main)])
XLSX="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def profile(pid):
    folder=api.get_desktop_profiles_dir()
    try:
        desktop.validate_desktop_profile_id(pid)
        p=desktop_identity.read_profile(folder,pid)
    except (OSError,ValueError):
        p=None
    if not p or p.profile_id!=pid or not p.window_binding or not p.executable_name:
        raise HTTPException(409,"请从应用目录重新选中窗口，完成识别和登记。")
    return p


def limit():
    return min(float(APPROVAL_CEILING),api.load_user_settings(api.RUNTIME_DIR).high_amount_threshold)


def definition(p):
    columns=sheet.fields(p)
    for column in columns:
        column["document"]=bool(desktop_outcome.business_id({column["key"]:"x"}))
    return dict(profile=p.profile_id,name=p.display_name,program=p.executable_name,fields=columns,
                receipt=sheet.receipt(p),version=intent.digest(p.model_dump(mode="json")))


def queue():
    return Queue(api.RUNTIME_DIR)


def worker_lock():
    return FileLock(str(api.RUNTIME_DIR / "desktop-batch-worker.lock"),timeout=0,thread_local=False)


@router.get("/targets")
def targets():
    items=[]
    for f in sorted(api.get_desktop_profiles_dir().glob("*.json")):
        try:
            p=desktop_identity.read_profile(f.parent,f.stem)
            if p and p.window_binding and p.executable_name and p.profile_id==f.stem:
                spec=definition(p)
                if spec["fields"]:
                    items.append(spec)
        except (OSError,ValueError):
            continue
    q=queue()
    recent=_recent(q)
    return dict(items=items,threshold=limit(),recent=recent,labels=sheet.LABELS)


def _recent(q):
    jobs=q.recent()
    # Read the original decision after returning from Approvals. refresh() never
    # dispatches the next row; continuation still requires explicit confirmation.
    changed=False
    for job in jobs:
        if job["state"] in {"WAITING","RUNNING","PAUSING","CANCELLING"}:
            state=refresh(q,job["id"])
            changed |= state["revision"]!=job["revision"]
    return q.recent() if changed else jobs


@router.get("/recent")
def recent(response:Response):
    response.headers["Cache-Control"]="no-store"
    return {"jobs":_recent(queue()),"labels":sheet.LABELS}


@router.get("/search")
def search(q:str,response:Response):
    response.headers["Cache-Control"]="no-store"
    return {"items":queue().search(q)}


def download(data,name):
    return Response(data,media_type=XLSX,headers={"Cache-Control":"no-store",
                    "Content-Disposition":f'attachment; filename="{name}.xlsx"'})


@router.get("/template/{pid}")
def template(pid:str):
    columns=definition(profile(pid))["fields"]
    names=[c["key"] for c in columns]
    if not any(c["document"] for c in columns) and "业务单号" not in names:
        names.insert(0,"业务单号")
    return download(sheet.workbook(names,[],"填报"),"BeeBridge-Desktop")


class Info(BaseModel,extra="forbid"):
    worksheet:str=Field(default="",max_length=100)
    header_row:int=Field(ge=1,le=1000,default=1)


class Preview(Info):
    include_hidden:str=Field(pattern="^(true|false)$",default="false")
    profile_id:str=Field(min_length=1,max_length=200)
    mapping:str=Field(min_length=2,max_length=65536)


@router.post("/inspect")
async def inspect(request:Request):
    opt,raw=await order_batches.read_upload(request,Info)
    try:
        data=await run_in_threadpool(sheet.describe,raw,opt.worksheet,opt.header_row)
        return {**data,"hash":hashlib.sha256(raw).hexdigest()}
    except sheet.SheetError as exc:
        raise HTTPException(422,str(exc)) from None


def _existing(pid):
    db=api.RUNTIME_DIR/"web_requests.db"
    with operation_store.transaction(db) as con:
        result=set()
        for (k,) in con.execute("SELECT k FROM operations"):
            tenant,target,action,number=json.loads(k)
            if tenant=="local" and action=="EXECUTE" and target.casefold()=="desktop:"+pid.casefold():
                result.add(number)
        return result


def _preview(opt,raw):
    p=profile(opt.profile_id)
    spec=definition(p)
    def distinct(pairs):
        result=dict(pairs)
        if len(result)!=len(pairs):
            raise ValueError()
        return result
    try:
        body=json.loads(opt.mapping,object_pairs_hook=distinct)
        mapping,reference,amount,mode=(body[k] for k in ("fields","reference","amount","mode"))
        if (not isinstance(mapping,dict) or not mapping or mode not in ("receipt","ledger","fill")
                or not all(isinstance(k,str) and k.strip() and len(k)<=160 for k in mapping.values())
                or not isinstance(reference,str) or not isinstance(amount,str)):
            raise ValueError()
    except (ValueError,KeyError,TypeError,RecursionError):
        raise HTTPException(422,"请核对字段、金额和业务单号映射。") from None
    if body.get("hash")!=hashlib.sha256(raw).hexdigest() or body.get("version")!=spec["version"]:
        raise HTTPException(409,"工作簿或应用已变化，请重新读取列名。")
    if mode=="receipt" and not spec["receipt"]:
        raise HTTPException(422,"没有唯一且可核实的保存按钮。请改为逐行仅填写，或使用独立核账模式。")
    fields={c["key"]:c for c in spec["fields"]}
    if not mapping.keys()<=fields.keys():
        raise HTTPException(422,"存在未登记、敏感或只读的目标字段。")
    required=[k for k,c in fields.items() if c["document"]]
    if len(required)>1 or (required and mapping.get(required[0])!=reference):
        raise HTTPException(422,"单号列须与窗口中唯一的业务单号对应。")
    threshold=limit()
    try:
        lease=desktop._current_window(p)
        # Registration does not persist live dropdown values. Read the allowed
        # options for validation, never the current value or any password.
        options={r["key"]:r["options"] for r in desktop_combo.read_choices(lease,p,None) if r["complete"]}
        for control in p.controls:
            if control.control_name in fields and control.field_key in options:
                fields[control.control_name]["options"]=options[control.field_key]
        rows=sheet.rows(raw,worksheet=opt.worksheet,header_row=opt.header_row,
                        include_hidden=opt.include_hidden=="true",mapping=mapping,reference=reference,
                        amount=amount,threshold=threshold,schema=fields)
        lease.check()
    except sheet.SheetError as exc:
        raise HTTPException(422,str(exc)) from None
    except desktop_target.WindowRefused as exc:
        raise HTTPException(409,str(exc)) from None
    file_label=body.get("filename","")
    metadata=dict(name=spec["name"],profile=p.profile_id,profile_hash=spec["version"],
                  filename=file_label[:180] if isinstance(file_label,str) else "",
                  window=[lease.pid,lease.hwnd,lease.title],threshold=threshold,mode=mode,
                  receipt=spec["receipt"] if mode=="receipt" else "",reference=reference,
                  amount_column=amount,mapping=mapping,worksheet=opt.worksheet,source_hash=body["hash"])
    return queue().create(metadata,rows,_existing(p.profile_id))


@router.post("/preview")
async def preview(request:Request):
    opt,raw=await order_batches.read_upload(request,Preview)
    await svc.ensure_operation_store()
    return await run_in_threadpool(_preview,opt,raw)


def _params(row):
    params=dict(row["params"])
    if not desktop_outcome.business_id(params):
        params["business_ref"]=row["ref"]
    return params


def _result(q,batch,row,out,approved=False):
    fields=dict(run=out.get("run_id",""),audit=out.get("audit_sha256",""),interrupt=out.get("interrupt_id",""))
    status=out.get("status")
    def finish(state,note):
        q.complete(batch["id"],row["row"],state,note,approved=approved,**fields)
    if status=="PENDING_APPROVAL" and fields["interrupt"]:
        finish("PENDING",out.get("message") or "请到审批中心处理原单")
    elif status in ("REJECTED_BLOCKED","REJECTED"):
        finish("REJECTED","已驳回，未执行")
    elif status=="APPROVED_NOT_EXECUTED":
        finish("REJECTED","审批未授权执行，未写入")
    elif out.get("idempotent_replay") and status in ("SAVED","COMPLETED"):
        finish("REUSED","仅查询原操作，未再次写入")
    elif status=="SAVED" and fields["audit"]:
        finish("SAVED","已通过独立台账核实")
    elif status=="COMPLETED" and fields["audit"] and batch["mode"]=="receipt":
        finish("RECEIPT","已核对软件回执，请按原单另查台账")
    elif status=="FILLED_ONLY" and batch["mode"]=="fill":
        finish("FILLED","只填入窗口。请人工核对后处理，下一行需确认空白表单。")
    else:
        finish("UNCERTAIN",(out.get("message") or out.get("summary") or
                            "未取得可靠凭据，请在原软件核对，勿重复执行。")[:350])


def refresh(q,bid):
    try:
        batch=q.get(bid)
    except KeyError:
        raise HTTPException(404,"找不到这个批次。") from None
    if batch["state"] in ("RUNNING","PAUSING","CANCELLING"):
        try:
            with worker_lock():
                q.recover(bid)
                batch=q.get(bid)
        except Timeout:
            return batch  # An active worker owns the lock. Its in-flight row is not a crash.
    if batch["state"]=="WAITING":
        row=next(r for r in batch["rows"] if r["state"]=="PENDING")
        key=intent.identity("local","desktop:"+batch["profile"],"EXECUTE",row["ref"])
        op=operation_store.inspect_operation(api.RUNTIME_DIR/"web_requests.db",key)
        if op and op["root_run_id"]==row["run"] and op["interrupt_id"]==row["interrupt"]:
            if op["state"] in {"VERIFIED","HOLD","UNVERIFIED","SAVED","FILLED_ONLY"}:
                out={**op["result"],"interrupt_id":row["interrupt"]}
                _result(q,batch,row,out,approved=True)
                batch=q.get(bid)
    return batch


@router.get("/jobs/{bid}")
def read(bid:str):
    return refresh(queue(),bid)


@router.get("/jobs/{bid}/export")
def export(bid:str):
    data=refresh(queue(),bid)
    return download(sheet.results(data),"BeeBridge-results-"+data["id"][:12])


async def _submit(q,batch,row):
    context={k:batch[k] for k in ("window","profile_hash","threshold","source_hash")}
    context.update(batch=batch["id"],mode=batch["mode"],source_row=row["row"],reference=row["ref"],
                   amount=row["amount"],previous=row["previous"],approval=row["approval"])
    try:
        p=profile(batch["profile"])
        request=desktop.DesktopAutoRunRequest(profile_id=p.profile_id,title_regex=p.window_title_regex,
                     params=_params(row),goal=batch["receipt"],auto_save=batch["mode"]=="ledger",
                     save_with_receipt=batch["mode"]=="receipt",dry_run_dialog_cancel=True)
        check=await desktop._run_desktop(request,excel_row=context)
    except HTTPException as exc:
        detail=exc.detail if isinstance(exc.detail,str) else "请核对登记和窗口后重新预检。"
        q.complete(batch["id"],row["row"],"BLOCKED","尚未派发，"+detail)
        return
    status=check.get("status")
    if (status not in ("DRY_RUN","APPROVAL_REQUIRED") or check.get("business_id")!=row["ref"]
            or (row["approval"] and status!="APPROVAL_REQUIRED")
            or (status=="APPROVAL_REQUIRED" and not check.get("approval_preview"))):
        q.complete(batch["id"],row["row"],"BLOCKED",check.get("message") or "预检无法核实原单，已停止。")
        return
    live=request.model_copy(update={"dry_run_dialog_cancel":False,
                                   "approval_request":check.get("approval_preview") or ""})
    result=await desktop._run_desktop(live,excel_row=context)
    _result(q,batch,row,result)


async def worker(q,batch,lock):
    try:
        while (row:=q.take(batch["id"])) is not None:
            try:
                await _submit(q,batch,row)
            except Exception as exc:
                log.error("Desktop batch interrupted: %s row %s (%s)",batch["id"],row["row"],type(exc).__name__)
                q.complete(batch["id"],row["row"],"UNCERTAIN","本次操作中断。请核对目标软件和运行历史，禁止重投。")
                return
            await asyncio.sleep(.18)
    finally:
        lock.release()


class Control(BaseModel,extra="forbid"):
    revision:int=Field(ge=1,strict=True)
    confirmed:bool=Field(default=False,strict=True)


@router.post("/jobs/{bid}/{command}")
async def control(bid:str,command:str,body:Control,background:BackgroundTasks):
    q=queue()
    run=command in {"start","resume","next"}
    if run and not body.confirmed:
        raise HTTPException(422,"请确认当前窗口、批次和动作。")
    lock=worker_lock()
    handoff=False
    try:
        if run:
            lock.acquire()
            batch=q.get(bid)
            p=profile(batch["profile"])
            lease=await run_in_threadpool(desktop._current_window,p)
            sheet.check_target(batch,p,lease,limit())
        q.control(bid,body.revision,command)
        updated=q.get(bid)
        if run:
            background.add_task(worker,q,updated,lock)
            handoff=True
        return updated
    except KeyError:
        raise HTTPException(404,"找不到批次。") from None
    except Timeout:
        raise HTTPException(409,"正在处理另一个桌面批次，请稍后再试。") from None
    except (desktop_target.WindowRefused,Conflict) as exc:
        raise HTTPException(409,str(exc)) from None
    finally:
        if run and lock.is_locked and not handoff:
            lock.release()
