"""Adapter from a frozen plan to the existing single-desktop execution boundary."""
from __future__ import annotations

import asyncio
from decimal import Decimal
import re
import time

import psutil


from apps.ops_console.backend import api
from packages.openjiuwen_legacy_mcp import (
    desktop_grid, desktop_outcome, desktop_session, desktop_tabs,
    desktop_target, desktop_transition, intent, operation_store,
)
from packages.openjiuwen_legacy_mcp.desktop_flow import window_stamp
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine
from packages.swarm_agents import plan_rules
from packages.swarm_agents.plan_library import PlanError
from . import desktop, plans

_REFUSED = desktop_target.WindowRefused
_KINDS = {"shipping":("open","carrier","shipment"),"contract":("basic","delivery","settlement")}
_OUTCOMES = {"shipping":("WINDOW_OPENED","BACKFILLED"),"contract":("NAVIGATED","NAVIGATED")}


def _block(message):
    raise _REFUSED("REVIEW_REQUIRED",message)


def check_destination(plan,target,index,step,prior,reference):
    """Confirm real scope, and do not let edited source pages or owners continue."""
    be,h=target.backend,target.hwnd
    kind=plan.flow.template
    if kind=="inventory":
        controls=be.inspect_controls(h)
        grid=desktop_grid.plan(h,be,controls,step.params,step.goal)
        if not grid or grid.blocked or grid.native.count!=12 or grid.active or any(grid.before):
            _block("请确认空白表头、12 行明细且没有尚未提交的编辑。")
        if len([n for n in controls if n.text==step.goal and n.visible and n.enabled
                and n.class_name.casefold()=="button"])!=1:
            _block("盘点保存动作不唯一。")
        return None
    if kind not in _KINDS:
        _block("当前模板不允许桌面写入。")
    view=desktop_transition.observe(be,h,_KINDS[kind][index])
    key=intent.identity("local","desktop:"+plan.flow.target,"EXECUTE",reference)
    if not view.accepts(key,step.goal,step.params):
        _block("窗口已有内容或目标字段与已确认步骤不一致。")
    if prior and not prior[0].proves(view,prior[1]):
        _block("前序页面、单号或回填内容已经变化。")
    if kind=="shipping" and index==0:
        expected=target.title.replace("发运单 ","承运登记 ",1)
        if expected==target.title or not re.search(target.pattern,expected):
            _block("当前应用未登记所属承运窗口，请同时核对主窗和子窗的窗口规则。")
    return view,step.params


async def await_ready(poll,seconds):
    """Poll read-only readiness only. Never retry a target action or suppress drift."""
    deadline=time.monotonic()+seconds
    while True:
        ready=poll()
        remaining=deadline-time.monotonic()
        if remaining<=0:
            _block("等待目标窗口或页签超时，已停止后续操作。")
        if ready:
            return
        await asyncio.sleep(min(remaining,0.1))


class Monitor:
    def __init__(self,plan,steps,threshold,stamp=None):
        self.plan=plan
        self.steps=steps
        self.threshold=threshold
        self.stamp=stamp
        self.initial=None
        self.index=0
        self.prior=None
        self.business_id=desktop_outcome.business_id(steps[0]["params"])
        if not self.business_id:
            plans.changed()

    def reference(self,index):
        node = next(n for n in self.plan.flow.nodes if n.id == self.steps[index]["node"])
        return dict(self.plan.ref(),node=self.steps[index]["node"],inputs=intent.digest(self.steps),
                    action=node.action,pickup=self.steps[0]["params"].get("交付方式")=="客户自提",
                    epoch=self.plan.epoch,stamp=self.bound,template=self.plan.flow.template,
                    policy=intent.digest(self.threshold))

    async def before(self,index,route,step,result):
        self.index=index
        seconds=self.steps[index]["wait_s"]
        if not seconds:
            return
        current=route.stack[-1]

        def ready():
            if step.target=="child":
                title=result.get("next_window")
                if not title:
                    _block("没有可验证的子窗口。")
                matches=current.backend.matching_windows("^"+re.escape(title)+"$")
                if len(matches)>1:
                    _block("子窗口不唯一。")
                return bool(matches)
            if step.target=="parent":
                if len(route.stack)<2:
                    _block("没有可核验的父窗口。")
                route.stack[-2].check()
                return True
            current.check()
            return not step.page or desktop_tabs.current_page(current.hwnd)==step.page
        await await_ready(ready,seconds)

    def check(self,index,target,step):
        if plans.binding(self.plan.flow)!=self.plan.skill_version or plans._threshold()!=self.threshold:
            if index:
                _block("目标配置或策略已改变，已停止后续动作。")
            plans.changed()
        self.bound=window_stamp(target,self.plan.flow.template)
        if index==0:
            self.initial=self.bound
            if self.stamp is not None and self.initial!=self.stamp:
                plans.changed()
            key=intent.identity("local","desktop:"+self.plan.flow.target,"EXECUTE",self.business_id)
            if operation_store.inspect_operation(api.RUNTIME_DIR/"web_requests.db",key):
                _block("原单已有登记，请打开历史与审计核对，禁止重新发送。")
        self.prior=check_destination(self.plan,target,index,step,self.prior,self.business_id)

    def may_advance(self,index,result):
        if index+1==len(self.steps):
            if result["status"]=="COMPLETED":
                result.update(status="UNVERIFIED",save_verified=False,
                              message="尚未独立核账，请按原单号只读核对，勿重复执行。")
            return False
        expected=_OUTCOMES[self.plan.flow.template][index]
        if (result["status"]==expected and not result.get("idempotent_replay")
                and result.get("action_id") and result.get("root_run_id")
                and result.get("business_id")==self.business_id
                and result.get("audit_status")=="SEALED" and result.get("audit_sha256")):
            return True
        if result["status"] in {"NAVIGATED","WINDOW_OPENED","BACKFILLED","COMPLETED"}:
            result.update(status="REVIEW_REQUIRED",save_verified=False,
                          message="转场或审计尚未核实，已停止后续步骤。")
        return False


def _compile(plan,values):
    try:
        return plan_rules.compile_desktop(plan.flow,values)
    except ValueError as exc:
        raise PlanError("INVALID_INPUT","请核对必填项、编号、日期、金额及当前分支。",
                        "Check the required inputs, ID, date, amount and branch.",422) from exc


async def _execute(monitor, *, dry):
    profile=desktop_session.registered_profile(api.get_desktop_profiles_dir(),monitor.plan.flow.target)
    if not profile:
        plans.changed()
    steps=[{k:s[k] for k in ("target","page","goal","params")} for s in monitor.steps]
    request=desktop.WorkflowRequest(title_regex=profile.window_title_regex,profile_id=profile.profile_id,
                                    steps=steps,dry_run_dialog_cancel=dry)
    try:
        return await desktop.execute_workflow(request, monitor=monitor)
    except (psutil.Error,OSError,ValueError) as exc:
        raise PlanError("REVIEW_REQUIRED","无法核对当前目标，请保留现场并查验原记录。",
                        "Target could not be verified. Preserve the window and check the record.") from exc


async def preview(plan,values,threshold):
    steps=_compile(plan,values)
    out=dict(token="",allowed=False,steps=steps,plan_version=plan.plan_version)
    if plan.flow.template=="contract":
        amount=Decimal(values["amount"])
        decision=PolicyEngine(threshold).evaluate("desktop.auto."+plan.flow.target,amount=float(amount))
        if decision!="allow" or amount>=Decimal(str(threshold)):
            return dict(out,reason="整单金额需要人工审核，本流程未开始录入，也未代为审批。",
                        en="Manual review required before the first edit. No actions or decisions were made."),None
    monitor=Monitor(plan,steps,threshold)
    result=await _execute(monitor,dry=True)
    out["report"]=result
    if (result.get("status")!="DRY_RUN" or result.get("suggestions") or not monitor.initial
            or result.get("business_id")!=monitor.business_id):
        return dict(out,reason="首窗未通过检查，请先核对目标、字段或原单登记。",
                    en="Review the first window, fields and existing registration before proceeding."),None
    out.update(allowed=True,reason="只检查了首窗，后续转场将在执行时逐步验证。",
               en="First window checked. Later transitions will be checked during execution.")
    return out,dict(steps=steps,values=values,stamp=monitor.initial,threshold=threshold)


async def run(plan,context):
    steps=_compile(plan,context["values"])
    if steps!=context["steps"]:
        plans.changed()
    monitor=Monitor(plan,steps,context["threshold"],context["stamp"])
    result=await _execute(monitor,dry=False)
    if result.get("status")!="COMPLETED":
        result["plan_stop"]=dict(node=steps[monitor.index]["node"],on_failure=steps[monitor.index]["on_failure"])
    result["workflow_plan"]=plan.ref()
    return result
