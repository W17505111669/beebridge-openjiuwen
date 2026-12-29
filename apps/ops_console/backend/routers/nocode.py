"""The ordinary console only reports availability. Mutations belong to the isolated host."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from packages.openjiuwen_legacy_mcp.desktop_diagnostics import Observation

from packages.swarm_agents.nocode_sheet import sheet, MAX_SIZE

log=logging.getLogger(__name__)
ERRORS={
    "POLICY":("当前操作需要审批或超出允许范围，已停止。","Outside the permitted scope or requires approval."),
    "INVALID_SHEET":("请使用单页 xlsx。保留表头和连续的纯值行，不要使用公式或隐藏行列。",
                     "Use one visible XLSX sheet with a header and contiguous plain values. No hidden cells or formulas."),
    "INCOMPLETE":("需要能完整读取的独立列表，请检查窗口和列名。","A complete, readable register is required."),
    "TARGET_CHANGED":("窗口、程序版本或字段已变化，请重新识别。","The window, version or field changed. Inspect again."),
    "PENDING":("有未核实的操作，请核查原单，勿重发。","An operation is uncertain. Inspect the original. Do not retry."),
    "STALE":("预览已失效，请刷新并先核查原单。","Preview expired. Refresh and check the original first."),
    "EARLY_SAVE":("检测到提前保存或窗口未还原，禁止发布。","Early change or unexpected restart. Publishing blocked."),
    "MISMATCH":("读回与原值不一致，请核对列表、字段及顺序。","Readback differs. Check fields, columns and order."),
    "AMBIGUOUS":("无法唯一匹配，请检查单号和示范值。","Ambiguous record. Check the key and sample values."),
    "INVALID":("字段、动作或输入不受支持。请先核查当前页面。","Unsupported field, action or input. Check the current screen."),
}


def failure(exc):
    code=str(exc) if isinstance(exc,ValueError) and str(exc) in ERRORS else "REVIEW_REQUIRED"
    zh,en=ERRORS.get(code,("无法确认当前状态，请先核对原单，勿重发。","State uncertain. Check the record. Do not resubmit."))
    return HTTPException(409,detail=dict(error_code=code,message=zh,en=en))


class Owner:
    def __init__(self,make):
        self.make=make
        self._apartment=None

    def _start(self):
        studio=self.make()
        if getattr(getattr(studio,"provider",None),"desktop",None):
            try:
                import uiautomation
                # Keep one balanced COM reference on this worker. Nested scan
                # scopes must never tear down UIA between read-only requests.
                self._apartment=uiautomation.UIAutomationInitializerInThread()
            except BaseException:
                studio.close()
                raise
        return studio

    def _stop(self):
        try:
            self.studio.close()
        finally:
            if self._apartment is not None:
                self._apartment.Uninitialize()
                self._apartment=None

    def __enter__(self):
        self.pool=ThreadPoolExecutor(1,thread_name_prefix="office-nocode")
        try:
            self.studio=self.pool.submit(self._start).result()
        except BaseException:
            self.pool.shutdown()
            raise
        return self

    def __exit__(self,*exc):
        try:
            self.pool.submit(self._stop).result()
        finally:
            self.pool.shutdown()

    async def call(self,fn,*args,observation_action=None):
        trace = Observation() if observation_action in ("open", "assist", "vision_frame") else None
        try:
            work = (trace.run, fn, *args) if trace else (fn, *args)
            task=asyncio.get_running_loop().run_in_executor(self.pool,*work)
            result = await asyncio.shield(task)
        except Exception as exc:
            error = failure(exc)
            if trace:
                if observation_action == "open" and type(exc) is ValueError and exc.args == ("NO_DESKTOP",):
                    trace.reason = "DESKTOP_UNAVAILABLE"
                diagnostic = trace.payload("A", open_only=observation_action == "open")
                if diagnostic:
                    error.detail["diagnostic"] = diagnostic
                    log.warning("Desktop observation stopped (%s, %s)", diagnostic["correlation_id"], diagnostic["reason"])
                    raise error from None
            log.warning("No-code request stopped (%s)",type(exc).__name__)
            raise error from None
        if trace and observation_action == "assist" and result.get("assist", {}).get("source") == "unavailable":
            diagnostic = trace.payload("A")
            if diagnostic:
                result["assist"]["diagnostic"] = diagnostic
                log.info("Desktop observation stopped (%s, %s)", diagnostic["correlation_id"], diagnostic["reason"])
        if trace and observation_action == "open" and result.get("state", {}).get("stage") == "blocked":
            diagnostic = trace.payload("A", open_only=True)
            if diagnostic:
                result["state"]["diagnostic"] = diagnostic
                log.warning("Desktop observation stopped (%s, %s)", diagnostic["correlation_id"], diagnostic["reason"])
        return result


def unique(pairs):
    if len(dict(pairs))!=len(pairs):
        raise ValueError("Duplicate JSON field")
    return dict(pairs)


def create_router(api,owner=None):
    router=APIRouter(prefix="/api/nocode",dependencies=[Depends(api.require_console_auth)])

    def active():
        if api._is_public_demo_mode() or api._is_local_desktop_mode() or owner is None:
            raise HTTPException(403,"Isolated console required")

    @router.get("")
    async def status():
        if owner is None:
            return {"enabled":False,"apps":[],"state":None}
        active()
        return await owner.call(owner.studio.status)

    if owner is None:
        return router

    @router.post("/command")
    async def command(request:Request):
        active()
        if request.headers.get("content-type","").split(";")[0].strip()!="application/json":
            raise HTTPException(415)
        try:
            raw=await request.body()
            if len(raw)>512*1024:
                raise HTTPException(413)
            data=json.loads(raw,object_pairs_hook=unique)
            if type(data) is not dict:
                raise ValueError("Object required")
        except (ValueError,TypeError,RecursionError):
            raise HTTPException(422,"Invalid command") from None
        if data.get("action")=="stop":
            if set(data)!={"action","rev","confirmed"} or data["confirmed"] is not True:
                raise HTTPException(422,"Invalid command")
            try:
                return owner.studio.request_stop(data["rev"])
            except ValueError as exc:
                raise failure(exc) from None
        return await owner.call(owner.studio.command,data,observation_action=data.get("action"))

    @router.post("/sheet")
    async def workbook(request:Request):
        active()
        async with request.form(max_files=1,max_fields=1) as form:
            if (set(form)!= {"file","rev"} or len(form.multi_items())!=2
                    or not getattr(form["file"],"filename","").lower().endswith(".xlsx")):
                raise HTTPException(422,"Expected one workbook")
            content=await form["file"].read(MAX_SIZE+1)
            rev=form["rev"]
        def read():
            studio=owner.studio
            if studio.stage!="ready" or studio.rev!=rev:
                raise ValueError("STALE")
            rows=sheet(content)
            reply=studio.command(dict(action="scan",rev=rev))
            return dict(reply,sheet=rows)
        return await owner.call(read)
    return router
