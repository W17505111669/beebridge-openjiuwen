"""Freshly grounded workbench editing targets. No foreground keyboard or clipboard fallback."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass,field
import re
from time import monotonic

from . import desktop_fields, desktop_region_probe, desktop_uia, intent
from .desktop_adapter import _bbox_iou,control_kind
from .desktop_region_map import structural
from .field_binding import sensitive_label


class Halt(RuntimeError):
    """Only messages supplied by the local program may reach the workbench."""


def require(ok,reason="原窗口或输入框已变化，请重新核对。"):
    if not ok:
        raise Halt(reason)


def safe_name(name):
    from .desktop_auto_agent import _is_sensitive_label
    return not (_is_sensitive_label(name) or sensitive_label(name) or
                re.search(r"口令|密钥|令牌|凭据|卡号|passw|secret|pin\b|credential",name,re.I))


@dataclass(frozen=True)
class Target:
    key:str
    source:str
    ref:str
    label:str
    rect:tuple
    box:tuple
    port:str
    child:int=0
    aid:str=""
    identity:str=field(default="",repr=False)

    @property
    def center(self):
        x,y,w,h=self.box
        return x+w//2,y+h//2

    def public(self):
        from .desktop_help import safe_field
        x,y,w,h=self.box
        left_px,t,width,height=self.rect
        return dict(field=self.source,target=self.ref,label=safe_field(self.label,1),port=self.port,
                    bounds=[round(v*1000) for v in ((x-left_px)/width,(y-t)/height,w/width,h/height)])


def _native_message(child,message,wparam=0,lparam=0):
    from ctypes import wintypes as wt
    send=ctypes.WinDLL("user32",use_last_error=True).SendMessageTimeoutW
    send.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM,wt.UINT,wt.UINT,ctypes.POINTER(ctypes.c_size_t)]
    send.restype=wt.LPARAM
    out=ctypes.c_size_t()
    require(send(child,message,wparam,lparam,2,1000,ctypes.byref(out)),
            "控件没有确认定向消息，保留现场，不重发。")
    return out.value


def _check_tree(gui,root,child,point):
    current=child
    for _ in range(40):
        parent=gui.GetParent(current)
        require(parent and gui.IsWindowVisible(current) and gui.IsWindowEnabled(current))
        local=gui.ScreenToClient(parent,point)
        require(gui.ChildWindowFromPointEx(parent,local,1)==current,"输入位置上有其他控件，已停止。")
        if parent==root:
            return
        current=parent
    raise Halt("无法复核控件层级。")


def _native(lease,target,op,value,closed,*,expected_text="",on_write=None):
    import win32gui as gui
    import win32process
    from .private_cua import _GuiInfo,_user32
    api=_user32()
    hwnd=target.child
    tid,pid=win32process.GetWindowThreadProcessId(hwnd)
    require(tid and pid==lease.pid and gui.IsChild(lease.hwnd,hwnd) and api.IsWindowUnicode(hwnd))
    name=gui.GetClassName(hwnd)
    style=gui.GetWindowLong(hwnd,-16)
    require(control_kind(name)=="edit" and not style&0x820 and not _native_message(hwnd,0x00D2),
            "CUA 不操作密码框或只读框。")
    require(lease.backend._window_rect(hwnd)==target.box)
    _check_tree(gui,lease.hwnd,hwnd,target.center)
    signature=intent.digest([tid,pid,hwnd,name,style,gui.GetParent(hwnd),
                             lease.backend._user32.GetDlgCtrlID(hwnd),target.box])
    require(not target.identity or signature==target.identity)
    length=_native_message(hwnd,0x000E)
    require(0<=length<=4096,"原值过长，未操作。")
    buf=ctypes.create_unicode_buffer(length+2)
    copied=_native_message(hwnd,0x000D,length+2,ctypes.addressof(buf))
    require(copied==length,"输入框在核对期间发生变化。")
    info=_GuiInfo(cbSize=ctypes.sizeof(_GuiInfo))
    require(api.GetGUIThreadInfo(tid,ctypes.byref(info)) and info.hwndActive in (None,lease.hwnd)
            and not (info.flags&0x1E or info.hwndMenuOwner or info.hwndMoveSize or info.hwndCapture),
            "目标窗口有弹窗、菜单或鼠标占用。")
    focused=info.hwndFocus==hwnd
    if op=="read":
        return signature,buf.value,focused
    require(buf.value==expected_text and not closed.is_set(),"执行期间原文发生变化或操作已取消，未覆盖。")
    lease.check(lease.hwnd,rescan=False)
    if op=="click":
        x,y=gui.ScreenToClient(hwnd,target.center)
        require(0<=x<32768 and 0<=y<32768)
        point=x|(y<<16)
        _native_message(hwnd,0x201,1,point)
        # Release only the addressed control, even when the click changed the focus.
        require(gui.IsChild(lease.hwnd,hwnd) and win32process.GetWindowThreadProcessId(hwnd)==(tid,pid))
        _native_message(hwnd,0x202,0,point)
    else:
        require(op=="type_text" and focused,"输入焦点已丢失，未发送文字。")
        text=ctypes.create_unicode_buffer(value)
        if on_write:
            on_write()
        require(_native_message(hwnd,0x000C,0,ctypes.addressof(text))==1,
                "目标未确认文字写入，保留现场。")


def _uia(lease,target,op,value,closed,*,lookup=None,expected_text="",on_write=None):
    auto=desktop_uia.auto
    require(auto is not None,"UI Automation 不可用，不能确认可编辑区域。")
    with auto.UIAutomationInitializerInThread():
        if lookup:
            ctrl,from_host=lookup(auto)
        else:
            ctrl=desktop_region_probe._deep_at(auto,lease,target.center,monotonic()+1.4)
            from_host=False
        require(ctrl is not None and ctrl.ControlTypeName in ("EditControl","DocumentControl"),
                "区域内没有独立、可回读的输入控件。")
        if lookup:
            owned,_=desktop_region_probe.editor_scope(ctrl,lease,target.child,host_tree=from_host)
            require(owned,"未能重新核实编辑器所属的宿主窗口，未输入。")
        else:
            require(ctrl.ProcessId==lease.pid and desktop_region_probe._belongs(ctrl,lease))
        require(not ctrl.IsPassword and ctrl.IsEnabled and not ctrl.IsOffscreen and ctrl.IsKeyboardFocusable)
        aid=str(ctrl.AutomationId or "")
        name=str(ctrl.Name or "")
        require((not target.aid or aid==target.aid) and safe_name(name) and safe_name(aid))
        bounds=desktop_region_probe._geometry(ctrl)
        require(_bbox_iou(bounds,target.box)>=.45 and desktop_region_probe._contains(bounds,target.center),
                "视觉区域与可编辑控件不一致，未操作。")
        runtime=tuple(ctrl.GetRuntimeId() or ())
        require(runtime,"无法稳定辨认同一输入框。")
        signature=intent.digest([runtime,aid,bounds,ctrl.ControlTypeName,lease.pid,int(ctrl.ProcessId),target.child])
        require(not target.identity or signature==target.identity)
        pattern=ctrl.GetPattern(auto.PatternId.ValuePattern)
        require(pattern is not None and not pattern.IsReadOnly,"目标没有可回读的可写 ValuePattern。")
        prior=pattern.Value
        require(type(prior) is str,"无法确认目标原值。")
        focused=bool(ctrl.HasKeyboardFocus)
        if op=="read":
            return signature,prior,focused
        require(prior==expected_text and not closed.is_set(),"执行期间原文发生变化或操作已取消，未覆盖。")
        lease.check(lease.hwnd,rescan=False)
        if op in ("click","focus"):
            # Named fields already dispatched a mouse gesture. Focus is a UIA-only action.
            require(ctrl.SetFocus(),"无法聚焦目标输入框。")
        else:
            require(op=="type_text" and focused and ctrl.HasKeyboardFocus,
                    "焦点已变化，未向其他控件输入。")
            if on_write:
                on_write()
            pattern.SetValue(value)


def access(lease,target,op="read",value=None,closed=None,*,lookup=None,expected_text="",on_write=None):
    """Only a named editor can replace its exact, locally observed prior value."""
    lease.check()
    require(lease.backend._window_rect(lease.hwnd)==target.rect,"窗口移动或缩放，请重新预检。")
    if op!="read":
        require((op in ("click","type_text") or (op=="focus" and lookup and target.port=="UIA"))
                and target.identity and closed is not None and not closed.is_set())
        require(type(expected_text) is str and
                (not expected_text or (lookup is not None and op in ("type_text","focus"))))
    if target.port=="Win32":
        return _native(lease,target,op,value,closed,expected_text=expected_text,on_write=on_write)
    require(target.port=="UIA")
    return _uia(lease,target,op,value,closed,lookup=lookup,expected_text=expected_text,on_write=on_write)


def visual_target(agent,registered,rect,key,source):
    """A user V reference names a region on the enrolled image, never an arbitrary coordinate."""
    from .desktop_sparse import public_regions
    scan=getattr(agent,"discovery",None)
    require(scan is not None and scan.metadata.get("vlm_status")=="ok","未取得当前视觉区域，请重新识别。")
    old=public_regions(registered.ai_enhancement.get("region_details"))
    named=[r for r in old if r["id"]==key.upper() and r.get("state") not in {"duplicate","ambiguous","conflict"}
           and "input" in (r.get("kind"),r.get("refined"))]
    require(len(named)==1,"登记时没有这个输入区域，请核对 V 编号。")
    enrolled=[n/1000 for n in named[0]["bounds"]]
    rows=scan.records.get("regions",[])
    refined={r["parent"]:r for r in scan.records.get("refinements",[])}
    hits=[r for r in rows if r["state"] not in {"duplicate","conflict","ambiguous"}
          and _bbox_iou(r["box"],enrolled)>=.65
          and refined.get(r["id"],r)["kind"]=="input"]
    require(len(hits)==1,"原视觉区域已变化或存在多个匹配，未操作。")
    require(hits[0]["id"]==key.upper(),"本次视觉区域编号有变化，请重新登记后核对目标。")
    region=refined.get(hits[0]["id"],hits[0])
    for control in registered.controls:
        if control.rel_bbox and _bbox_iou(control.rel_bbox,region["box"])>.35:
            require(control.control_type=="Edit" and control.action=="set_text"
                    and not control.high_risk and safe_name(control.control_name),
                    "视觉区域与受保护控件或其他操作重叠，未派发。")
    require(not registered.high_risk_threshold_field,"已登记风险字段的窗口请使用字段名及原审批流程。")
    x,y,w,h=region["box"]
    left_px,t,width,height=rect
    box=(left_px+round(width*x),t+round(height*y),round(width*w),round(height*h))
    return Target(key,source,hits[0]["id"],key,tuple(rect),box,"UIA")


def locate(agent,registered,nodes,values,rect):
    from .desktop_draft import eligible
    mapping=eligible(agent,nodes,values)
    refs={id(n):row["id"] for row,n in structural(nodes)}
    targets=[]
    for idx,key in enumerate(values,1):
        field=f"F{idx}"
        require(safe_name(key),"敏感或受保护资料不能使用 CUA 草稿。")
        if re.fullmatch(r"V[0-9]{2}",key,re.I):
            target=visual_target(agent,registered,rect,key,field)
        else:
            binding=mapping.get(key)
            require(binding is not None,f"{field} 无法唯一定位，请使用准确的字段名或已登记的 V 编号。")
            n=binding.node
            label=binding.label
            base=re.sub(r"#[0-9]+$","",key)
            require(desktop_fields.normalized(base)==desktop_fields.normalized(label) and safe_name(label)
                    and not n.evidence_role and id(n) in refs,
                    f"{field} 标签、用途或可写性无法确认。")
            kind=control_kind(n.class_name)
            require(kind in ("edit","uia:edit","uia:document") and not binding.kind,
                    "CUA 定向输入仅支持文本框。下拉或联动项请使用普通填写。")
            native=kind=="edit"
            require((native and n.control_id.isdecimal()) or
                    (not native and n.control_id.startswith("uia:") and not n.control_id.startswith("uia:unbound:")))
            matches=[c for c in registered.controls if c.automation_id==n.control_id and c.action=="set_text"]
            require(len(matches)==1 and matches[0].control_type=="Edit" and not matches[0].high_risk
                    and safe_name(matches[0].control_name)
                    and desktop_fields.normalized(matches[0].control_name)==desktop_fields.normalized(label),
                    "已登记控件身份不匹配，请先重新识别。")
            if registered.high_risk_threshold_field:
                from .desktop_money import profile_limit_reason
                risk=desktop_fields.normalized(registered.high_risk_threshold_field)
                if risk in {desktop_fields.normalized(label),desktop_fields.normalized(matches[0].field_key)}:
                    require(not profile_limit_reason(registered,values[key]),"该字段需要原审批流程。")
            box=tuple(n.screen_bbox)
            target=Target(key,field,refs[id(n)],label,tuple(rect),box,"Win32" if native else "UIA",
                          int(n.control_id) if native else 0,"" if native else n.control_id[4:])
        x,y,w,h=target.box
        left_px,t,width,height=rect
        require(left_px<=x and t<=y and w>4 and h>4 and x+w<=left_px+width and y+h<=t+height,
                "目标必须完整显示在绑定窗口内。")
        require(all(other.ref!=target.ref and _bbox_iou(other.box,target.box)<.45 for other in targets),
                "多个资料项指向同一位置，未操作。")
        targets.append(target)
    return targets
