"""Explicit create and single-save commands for registered native record editors."""
from __future__ import annotations

from collections import Counter
from ctypes import wintypes
from dataclasses import asdict
import logging
import re
import time
from uuid import uuid4

from . import desktop_session, desktop_register, desktop_review, desktop_target, intent
from .audit_facts import evidence, projection
from .desktop_adapter import (Win32DesktopBackend, control_kind, _pair_neighbor_label,
                              _DESKTOP_INPUT_CLASSES, _DESKTOP_BUTTON_CLASSES)
from .desktop_fields import normalized
from .desktop_target import WindowRefused
from .schemas import AuditBundle
from .saga_checkpointer import PolicyEngine

_CAPTIONS = {
    "new":{"new","new record","new entry","新建","新增","新建记录"},
    "save":{"save","save record","save entry","保存","保存记录","add record","add new record","insert record"},
}
_OTHER_COMMIT = re.compile(r"^(?:save|add|insert|commit|register|submit|post|apply|保存|提交|入账|确认提交|登记|ذخیره|ثبت|حفظ|تسجيل|שמור)",re.I)
_SEARCH = {"search","find","filter","lookup","query","搜索","筛选","查询","查找"}


def require(condition,message):
    if not condition:
        raise WindowRefused("INPUT_UNVERIFIED",message)


def unique(controls,role,*,allow_disabled=False):
    from packages.swarm_agents.nocode_rules import translated_save
    choices=[]
    for n in controls:
        if not n.visible or control_kind(n.class_name) not in _DESKTOP_BUTTON_CLASSES:
            continue
        caption=" ".join(n.text.replace("&","").casefold().split())
        if caption in _CAPTIONS[role] or (role=="save" and translated_save(caption)):
            choices.append(n)
        elif role=="save" and _OTHER_COMMIT.search(caption):
            raise WindowRefused("INPUT_UNVERIFIED","存在其他提交动作，无法安全选择保存按钮。")
    require(len(choices)==1,"未找到唯一的新建按钮。" if role=="new" else "未找到唯一的保存按钮，请使用仅填写。")
    chosen,=choices
    require(chosen.control_id.isdecimal() and int(chosen.control_id)>0 and control_kind(chosen.class_name)=="button"
            and chosen.win_style & 15 in (0,1,11) and (allow_disabled or chosen.enabled),
            "按钮仍被禁用或无法绑定，已停止。")
    return chosen


def button_key(n):
    return intent.digest([n.control_id,n.class_name,n.parent_id,n.native_id,n.text,n.rel_bbox,n.win_style & 15])


_RECEIPT_CAPTION = re.compile(
    r"保存(?:单据|记录|表单|数据|订单|采购单|申请单|发运单|明细|合同)?|提交(?:申请|报销|表单|单据)"
    r"|save(?: record| entry| form| data| order| document)?", re.I)


def receipt_target(profile, controls, goal):
    """An explicitly selected caption cannot drift to a menu, a fuzzy hit or a model suggestion."""
    message = "无法核实唯一的原保存按钮，请重新选窗并识别。"
    require(profile and profile.window_binding and not profile.high_risk_actions
            and _RECEIPT_CAPTION.fullmatch(goal), message)
    declared = [c for c in profile.controls if c.control_type == "Button"
                and _RECEIPT_CAPTION.fullmatch(c.control_name)]
    require(len(declared) == 1 and declared[0].control_name == goal and not declared[0].high_risk
            and declared[0].action == "click", message)
    candidates = [n for n in controls if n.visible and control_kind(n.class_name) in _DESKTOP_BUTTON_CLASSES
                  and _OTHER_COMMIT.match(n.text.replace("&", "").strip())]
    require(len(candidates) == 1, message)
    node, = candidates
    require(node.text == goal and node.enabled and not node.read_only and node.control_id.isdecimal()
            and int(node.control_id) > 0 and control_kind(node.class_name) == "button"
            and node.win_style & 15 in (0, 1, 11), message)
    return node


def complete(form):
    """An empty search field is not part of the record. Do not skip other fields."""
    if set(form.original)!=set(form.labels) or any(
            n.get("visible") and (control_kind(n.get("class_name","")) in {"uia:checkbox","uia:radiobutton"}
                                 or "sysdatetimepick32" in n.get("class_name","").casefold().split("."))
            for n in getattr(form,"shape",{}).values()):
        return False
    return bool(form.approved) and all(
        (cid in form.approved and normalized(label) not in _SEARCH and not form.original[cid])
        or (cid not in form.approved and normalized(label) in _SEARCH and not form.original[cid])
        for cid,label in form.labels.items())


def ready(plan,live):
    """Accept the original list or an exact echo of the previously blank editing row."""
    if (not live or not live.editable or plan["stamp"]!=live.stamp or plan["layout"]!=live.layout
            or not desktop_review.identifiers_match(plan,live)
            or desktop_review._binding(plan,live)!="SAME" or plan["columns"]!=intent.digest(live.headers)
            or plan["unread"]!=list(live.unread) or intent.digest(live.values)!=plan["expected"]):
        return False
    expected=Counter(plan["prior"])
    if plan.get("editing_row"):
        expected[plan["expected"]]+=1
    return Counter(intent.digest(r) for r in live.rows)==expected


def post(backend,hwnd,node,boundary=None):
    """One addressed native button notification. Never retry on failure or timeout."""
    child=int(node.control_id)
    desktop_target.guard(backend,hwnd,child,rescan=True)
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        role=auto.ControlFromHandle(child)
        require(role and role.ControlTypeName=="ButtonControl" and not role.IsPassword
                and role.IsEnabled and not role.IsOffscreen and role.NativeWindowHandle==child
                and role.ProcessId==backend.window_process_id(hwnd)
                and role.Name.replace("&","").strip()==node.text.replace("&","").strip(),
                "未能独立确认原按钮类型、名称或所属程序。")
    desktop_target.guard(backend,hwnd,child,rescan=True)
    require(backend._get_text(child)==node.text and backend._get_class_name(child)==node.class_name
            and backend.window_process_id(child)==backend.window_process_id(hwnd)
            and backend._user32.GetWindowLongW(wintypes.HWND(child),-16)&15==node.win_style&15
            and node.win_style&15 in (0,1,11),
            "提交前控件已变化。")
    if boundary:
        boundary()
    require(backend._post_message(wintypes.HWND(child),0xF5,0,0),"窗口未接受动作，请核对原任务。")


def dispatch_save(agent,form,profile,lease,result):
    """Inside the original write permit, after the audit of the verified fill."""
    plan=form.review_plan
    if not plan.get("save_button") or not form.review_verified or not result.audit_sha256:
        return
    try:
        agent.check_write()
        live=desktop_register.observe(lease,profile,plan if plan["version"]==2 else plan["ids"])
        if not ready(plan,live):
            return
        controls,_=agent._inspect_controls_for_hwnd(form.hwnd)
        button=unique(controls,"save")
        if button_key(button)!=plan["save_button"]:
            return
        agent.check_write()
        def sending():
            form.action_started=True
            result.save_attempted=True
            result.button_clicked=button.text
            result.step_timeline.append({"step":"automatic_save","status":"attempted"})
            result.message="已尝试保存，尚未核实结果。请仅重新查账，勿再次保存。"
        post(agent.backend,form.hwnd,button,sending)
        if plan.get("dismiss_save_notice"):
            from . import desktop_notice
            desktop_notice.dismiss(agent, form, lease, live.headers, result)
    except Exception as exc:
        # A posted message may already have taken effect. Continue to read-only
        # reconciliation with the same action and never use a backup click.
        logging.getLogger(__name__).warning("Automatic save paused (%s)",type(exc).__name__)
    finally:
        if not result.save_attempted:
            result.step_timeline.append({"step":"automatic_save","status":"blocked"})


def settle(db,ledger,action,lease,profile):
    def probe(profile_id,selector):
        if not profile or profile.profile_id==profile_id:
            try:
                return desktop_register.observe(lease,profile,selector)
            except (desktop_review.Refused,ValueError):
                return None
        return None
    deadline=time.monotonic()+2.5
    while True:
        state=desktop_review.resolve(db,ledger,action,"check",None,probe)
        if state["status"]=="MATCH" and state.get("reason")!="LEGACY_REBOUND":
            return desktop_review.resolve(db,ledger,action,"saved",state["token"],probe,automatic=True)
        if time.monotonic()>=deadline or state["status"] not in ("DRAFT","UNAVAILABLE"):
            return None
        time.sleep(.16)


def list_entry(controls):
    """Only a named entry command on a page with no record editors or choices."""
    from packages.swarm_agents.nocode_rules import button as declared
    entries = []
    for node in controls:
        kind = control_kind(node.class_name)
        require(kind not in _DESKTOP_INPUT_CLASSES and
                "sysdatetimepick32" not in node.class_name.casefold().split("."),
                "已有输入控件，请先核对当前表单。")
        if kind not in _DESKTOP_BUTTON_CLASSES or not node.visible:
            continue
        text = " ".join(node.text.replace("&", "").casefold().split())
        require(kind == "button" and node.win_style & 15 in (0, 1, 11), "列表含未核实的选项。")
        if declared(text, "open") and re.match(r"^(?:(?:new|add|create) |新建|新增|添加)", text):
            entries.append(node)
        elif re.match(r"^(?:new|add|create|insert|submit|post|apply|新建|新增|添加|提交)", text):
            raise WindowRefused("INPUT_UNVERIFIED", "存在含义不明的新建或提交操作。")
    require(len(entries) == 1 and entries[0].enabled and entries[0].control_id.isdecimal(),
            "未找到唯一的新建入口。")
    return entries[0]


def new_target(be,hwnd,controls):
    button=unique(controls,"new")
    disabled=[]
    for n in controls:
        kind=control_kind(n.class_name)
        if kind not in _DESKTOP_INPUT_CLASSES:
            continue
        require(n.visible and n.control_id.isdecimal() and not n.win_style & 0x20,"存在无法核实的输入框。")
        if be.writable_child(hwnd,int(n.control_id)):
            label=normalized(_pair_neighbor_label(n,controls) or "")
            require(label in _SEARCH and not n.text,"表单已开启或存在筛选条件，请先处理当前内容。")
        else:
            disabled.append(n)
    require(disabled,"无法核实是否有未保存草稿，请先检查原窗口。")
    return button


def create_form(db,ledger,directory,profile_id,pattern,threshold):
    """Open an inactive form exactly once, with no values and no save authority."""
    # In a console thread pool, keep COM alive across the list checks, the
    # independent button inspection and the final one-use permit check.
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        return _create_form(db, ledger, directory, profile_id, pattern, threshold)


def _create_form(db,ledger,directory,profile_id,pattern,threshold):
    from packages.swarm_agents.runtime import Run, WriteGate
    from .legacy_observation import permits, reject_startup
    ledger.check_write()
    profile=desktop_session.registered_profile(directory,profile_id)
    require(profile and profile.profile_id==profile_id and pattern==profile.window_title_regex,"应用配置已变化，请重新识别。")
    be=Win32DesktopBackend()
    be.window_binding=profile.window_binding
    lease=desktop_target.WindowLease.capture(be,pattern)
    app=desktop_session.application(be,lease.pid,lease.title,profile)
    desktop_session.require_generic_access(db.parent,app,be._get_process_path(lease.pid))
    require(PolicyEngine(threshold).evaluate("desktop.auto."+profile_id)=="allow","当前策略不允许自动新建。")
    controls=be.inspect_controls(lease.hwnd)
    reject_startup(lease.title,controls)
    list_only = not any(control_kind(n.class_name) in _DESKTOP_INPUT_CLASSES for n in controls)
    def target(nodes):
        return list_entry(nodes) if list_only else new_target(be, lease.hwnd, nodes)
    button=target(controls)
    register = ""
    if list_only:
        require(profile.window_binding and not be.inspect_menu_tree(lease.hwnd),
                "请先明确选定列表窗口，核实新建入口。")
        register = desktop_register.list_signature(lease)
    require(permits(controls,button.text,{}) and not profile.high_risk_actions,"该窗口需要人工新建。")
    edits={n.control_id for n in controls if control_kind(n.class_name)=="edit" and
           not be.writable_child(lease.hwnd,int(n.control_id))}
    require(edits or register,"未找到可验证的新建表单。")
    rid="dnew_"+uuid4().hex
    run=Run(db,rid)
    key=intent.identity("local","desktop:"+profile_id,"OPEN_FORM",rid)
    desktop_session.bind(db,key,app,rid,new_form=True)
    digest=intent.digest([key,app,lease.hwnd,lease.pid,[asdict(n) for n in controls],register])
    def check():
        ledger.check_write()
        lease.check()
        require(desktop_session.registered_profile(directory,profile_id)==profile and
                be.inspect_controls(lease.hwnd)==controls and target(controls)==button and
                (not register or desktop_register.list_signature(lease) == register),
                "新建前窗口内容已变化。")
    check()
    require(not run.claim(key,"CREATE",digest),"已处理该新建请求。")
    try:
        run.current.authorize(digest,run.deadline)
        check()
        post(be,lease.hwnd,button,WriteGate(run.current,check))
        for _ in range(15):
            time.sleep(.08)
            lease.check()
            if register:
                from .desktop_adapter import inspect_controls_hybrid
                controls_now, _ = inspect_controls_hybrid(be, lease.hwnd, be._window_rect(lease.hwnd))
                edits = {n.control_id for n in controls_now if control_kind(n.class_name) in _DESKTOP_INPUT_CLASSES}
                if not edits:
                    continue
            else:
                controls_now=be.inspect_controls(lease.hwnd)
            opened={n.control_id for n in controls_now if n.control_id in edits and n.visible and
                    n.control_id.isdecimal() and not n.read_only and be.writable_child(lease.hwnd,int(n.control_id))
                    and not n.text and (not register or _pair_neighbor_label(n, controls_now))}
            if opened==edits:
                break
        require(edits and opened==edits and (not register or desktop_register.list_signature(lease) == register),
                "未能核实新建后的空白表单，请在原窗口核对，勿重复点击。")
        facts=evidence(rid,profile_id,"COMPLETED",app_type="desktop",level="DESKTOP_READBACK",
                       refs={"button":button_key(button),"empty_fields":len(edits),
                             **({"register": register} if register else {})})
        facts["action_id"]=run.action_id
        proof=ledger.seal(AuditBundle(run_id=rid,idempotency_key=rid,tool_name="desktop.new."+profile_id,
                         tier_used="NativeNewForm",twin_verified=False,reconciliation_rate=None,
                         outcome="COMPLETED",evidence_v2=facts))
        run.finish(dict(run_id=rid,profile_id=profile_id,status="COMPLETED",**projection(proof)))
        require(proof.bundle_sha256,"新建后存证未完成，请核对原窗口。")
        return dict(status="READY",message="已新建并核对空白表单。")
    finally:
        if run.current.phase in {"SENDING","RESERVED","AUTHORIZED"}:
            run.finish(dict(run_id=rid,profile_id=profile_id,status="UNVERIFIED"))
