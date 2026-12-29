"""Read-only visual field enrollment from one live, user-selected scan.

The browser can submit a ticket, a V number, and a name. Coordinates, window identity
and the resulting control specification are owned by the local process.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import ctypes
from dataclasses import dataclass,field
import io
import re
import secrets
import threading
import time
import unicodedata
from uuid import uuid4

from PIL import Image, ImageChops

from . import desktop_target, desktop_session, intent
from .audit_facts import evidence
from .desktop_adapter import _bbox_iou, _DESKTOP_BUTTON_CLASSES, control_kind
from .desktop_fields import normalized
from .desktop_region_map import pixels
from .desktop_scan_archive import ScanArchive
from .schemas import AuditBundle,DesktopControlSpec

PREFIX="visual:"
CLASS="CUA:VisualEdit"
TTL=900
_OFFERS=OrderedDict()
_LOCK=threading.RLock()


def check(valid,message="识别结果已变化，请重新识别窗口。"):
    if not valid:
        raise desktop_target.WindowRefused("REVIEW_REQUIRED",message)


def visual(c):
    return (getattr(c,"class_name","")==CLASS or getattr(c,"automation_id","").startswith(PREFIX)
            or getattr(c,"field_key","").startswith("bb_visual_"))


def title(value):
    text=unicodedata.normalize("NFKC",value).strip()
    check(1<=len(text)<=48 and text.isprintable() and
          re.fullmatch(r"[\w\u3400-\u9fff][\w\u3400-\u9fff .()/-]*",text)
          and text.casefold() not in {"constructor","prototype","__proto__","business_ref","goal",
              "title_regex","profile_id","params","approved","auto_save","save_profile","save_with_receipt",
              "dry_run_dialog_cancel","cua文本"} and not re.fullmatch(r"[VWUR]\d+",text,re.I)
          and not text.casefold().startswith("bb_visual_") and normalized(text),
          "请用 1 至 48 个字命名，不能使用编号、系统参数或特殊分隔符。")
    return text


def scope(profile):
    return intent.digest([profile.profile_id,profile.window_binding,profile.window_title_regex,
                          profile.executable_name.casefold()])


def field_for(profile,record):
    check(record["scope"]==scope(profile),"该视觉输入框属于另一个窗口，请重新确认。")
    return DesktopControlSpec(field_key="bb_visual_"+record["id"],control_type="Edit",
        automation_id=PREFIX+record["id"],control_name=record["name"],class_name=CLASS,
        rel_bbox=tuple(record["box"]),action="set_text")


def attach(profile,spec):
    """A confirmed alias replaces the corresponding editor in the visible form, never a button."""
    controls=[]
    for current in profile.controls:
        if current.automation_id==spec.automation_id:
            continue
        overlaps=current.rel_bbox and _bbox_iou(current.rel_bbox,spec.rel_bbox)>.65
        if overlaps and visual(current):
            raise desktop_target.WindowRefused("REVIEW_REQUIRED","此处已有命名的文字框，不能重复添加。")
        if overlaps and current.control_type=="Edit" and current.action=="set_text" and not current.high_risk:
            continue
        check(normalized(current.control_name or current.field_key)!=normalized(spec.control_name),
              "这个名称已被占用，请换一个字段名。")
        controls.append(current)
    return profile.model_copy(update={"controls":[*controls,spec]})


def binding_path(runtime,key):
    check(re.fullmatch(r"[0-9a-f]{32}",key))
    folder=runtime/"visual_inputs"
    check(folder.resolve()==runtime.resolve()/"visual_inputs")
    path=folder/(key+".json")
    check(path.resolve()==folder.resolve()/path.name)
    return path


def load_binding(runtime,profile,spec):
    from .storage_utils import locked_read_json
    key=spec.automation_id.removeprefix(PREFIX)
    item=locked_read_json(binding_path(runtime,key),{})
    check(isinstance(item,dict) and item.get("id")==key and item.get("confirmed") is True
          and item.get("audit") and field_for(profile,item)==spec,
          "视觉输入框缺少有效的登记记录，请重新识别。")
    return item


def validate_profile(runtime,profile):
    seen=set()
    for control in profile.controls:
        if visual(control):
            load_binding(runtime,profile,control)
            name=normalized(control.control_name)
            check(name not in seen and sum(normalized(c.control_name or c.field_key)==name
                  for c in profile.controls)==1,"视觉输入框与其他字段重名。")
            seen.add(name)


def retain(runtime,prior,profile):
    if not prior or not getattr(profile,"window_binding","") or scope(prior)!=scope(profile):
        return profile
    for spec in prior.controls:
        if visual(spec):
            load_binding(runtime,prior,spec)
            profile=attach(profile,spec)
    return profile


@dataclass
class Offer:
    lease:object
    profile:object
    scan_id:str
    size:tuple
    dpi:tuple
    regions:dict
    stored:bool
    deadline:float
    used:set=field(default_factory=set)


def _sample(image,box):
    x,y,w,h=pixels(box,image.size)
    # Include nearby structure and a high-resolution centre sample (independent of screen origin).
    a,b=x+w//2,y+h//2
    outer=(max(0,x-16),max(0,y-12),min(image.width,x+w+16),min(image.height,y+h+12))
    middle=(max(0,a-26),max(0,b-18),min(image.width,a+26),min(image.height,b+18))
    return tuple(image.crop(area).convert("RGB").resize((76,48)) for area in (outer,middle))


def same_area(a,b):
    for first,second in zip(a,b, strict=False):
        histogram=ImageChops.difference(first,second).convert("L").histogram()
        if sum(histogram[18:])>first.width*first.height*.055:
            return False
    return True


def offer(scan,profile,stored):
    if not (scan and getattr(scan,"used",False) and scan.frame and profile.window_binding
            and scan.metadata.get("vlm_status")=="ok" and scan.metadata.get("scan_id")):
        return None
    regions={}
    with Image.open(io.BytesIO(scan.frame)) as image:
        for row in scan.records["regions"]:
            box=tuple(row["box"])
            if row["state"]=="duplicate" or not re.fullmatch(r"V\d{2}",row["id"]):
                continue
            region_kind=row.get("analysis",{}).get("role") or row["kind"]
            may_have_caret=(row["kind"]=="input" or region_kind in ("input","editor","search"))
            regions[row["id"]]=(box,_sample(image,box),may_have_caret)
    if not regions:
        return None
    lease=scan.lease
    scan.check(lease.backend,lease.hwnd,scan.rect)
    dpi=lease.backend._window_and_monitor_dpi(lease.hwnd)
    grant=Offer(lease,profile.model_copy(deep=True),scan.metadata["scan_id"],tuple(scan.rect[2:]),
                tuple(dpi),regions,stored,time.monotonic()+TTL)
    ticket=secrets.token_hex(32)
    with _LOCK:
        for key,old in list(_OFFERS.items()):
            if old.deadline<=time.monotonic() or old.lease.hwnd==lease.hwnd:
                _OFFERS.pop(key,None)
        _OFFERS[ticket]=grant
        while len(_OFFERS)>12:
            _OFFERS.popitem(last=False)
    return dict(ticket=ticket,scan_id=grant.scan_id,regions=list(regions),expires_in=TTL)


def enrolled(profile):
    """Promote the unsaved discovery only after the operator completes normal registration."""
    with _LOCK:
        for item in _OFFERS.values():
            if (scope(item.profile)==scope(profile) and item.scan_id==profile.ai_enhancement.get("scan_id")
                    and item.profile.controls==profile.controls):
                item.stored=True
                item.profile=profile.model_copy(deep=True)


def get_offer(ticket,scan_id,region):
    with _LOCK:
        grant=_OFFERS.get(ticket)
        check(grant is not None and grant.scan_id==scan_id and grant.deadline>time.monotonic()
              and region in grant.regions,"本次选区已过期或窗口已重扫，请重新识别。")
        check(region not in grant.used,"该区域已登记，请在操作台查看对应文字框。")
        return grant


def thread_state(tid):
    from .private_cua import _GuiInfo,_user32
    ui=_user32()
    info=_GuiInfo(cbSize=ctypes.sizeof(_GuiInfo))
    check(ui.GetGUIThreadInfo(tid,ctypes.byref(info)),"无法核对窗口菜单和焦点。")
    return info


def point_for(rect,box):
    left,top,width,height=rect
    x,y,w,h=box
    check(w>0 and h>0 and min(x,y)>=0 and x+w<=1.000001 and y+h<=1.000001)
    px,py=int((x+w/2)*width),int((y+h/2)*height)
    check(0<=px<width and 0<=py<height)
    return left+px,top+py


def locate(lease,point):
    """Hit-test only the bound window's client tree. Never use the global cursor."""
    import win32gui as gui
    import win32process
    current=lease.hwnd
    lease.check()
    for _ in range(32):
        tid,pid=win32process.GetWindowThreadProcessId(current)
        check(tid and pid==lease.pid and gui.IsWindowVisible(current) and gui.IsWindowEnabled(current),
              "目标区域被禁用或不属于已选程序。")
        x,y=gui.ScreenToClient(current,point)
        left_px,t,r,b=gui.GetClientRect(current)
        check(left_px<=x<r and t<=y<b and 0<=x<32768 and 0<=y<32768,
              "目标位于标题栏、窗口边框或客户区外，未点击。")
        child=gui.ChildWindowFromPointEx(current,(x,y),1)
        if child in (None,0,current):
            check(gui.GetClassName(current)!="#32768","请先关闭已有菜单。")
            return (current,tid,gui.GetClassName(current),x|(y<<16))
        check(gui.IsChild(lease.hwnd,child))
        current=child
    check(False,"无法唯一定位目标子窗口。")




def check_editor_point(profile,box):
    # A large visual box can contain a much smaller button at its centre even with low IoU.
    x,y,w,h=box
    cx,cy=x+w/2,y+h/2
    for c in profile.controls:
        if not c.rel_bbox:
            continue
        left_px,t,cw,ch=c.rel_bbox
        inside=left_px<=cx<left_px+cw and t<=cy<t+ch
        if inside or _bbox_iou(c.rel_bbox,box)>.35:
            check(not c.high_risk,"该区域与受保护控件重叠，未派发左键。")
        if inside:
            check(c.control_type not in {"Button","MenuItem","RadioButton","CheckBox"} and
                  c.action not in {"click","click_canvas"},
                  "区域中心是按钮或菜单。请选择文字输入位置，未点击。")


def target_snapshot(grant,region):
    lease=grant.lease
    be=lease.backend
    lease.check()
    rect=be._window_rect(lease.hwnd)
    check(tuple(rect[2:])==grant.size and tuple(be._window_and_monitor_dpi(lease.hwnd))==grant.dpi,
          "窗口大小或缩放已变化，请重新识别。")
    check(be.binding_for(lease.hwnd)==grant.profile.window_binding)
    box,sample,_=grant.regions[region]
    point=point_for(rect,box)
    hit=locate(lease,point)
    check(control_kind(hit[2]) not in _DESKTOP_BUTTON_CLASSES,
          "现场命中按钮，未点击。请选择文字输入位置。")
    info=thread_state(hit[1])
    check(not (info.hwndMenuOwner or info.hwndMoveSize or info.hwndCapture or info.flags&0x1E),
          "请先关闭已有菜单或结束拖动，再验证选区。")
    png,measured=be.capture_window_png(lease.hwnd)
    check(measured==rect and be._window_rect(lease.hwnd)==rect)
    with Image.open(io.BytesIO(png)) as current:
        check(same_area(sample,_sample(current,box)),"所选区域画面已改变，请重新识别后再选取。")
    lease.check()
    check(locate(lease,point)==hit)
    return rect,point,hit


async def bind(runtime,directory,ledger,request):
    """Register a field using the scan's trusted coordinates. No desktop input capability here."""
    from packages.twin_sandbox.profiles import register_desktop_profile
    from .storage_utils import atomic_write_json
    grant=get_offer(request.ticket,request.scan_id,request.region)
    profile=grant.profile
    name=title(request.name)
    box=grant.regions[request.region][0]
    check_editor_point(profile,box)
    for c in profile.controls:
        if c.rel_bbox and _bbox_iou(c.rel_bbox,box)>.35:
            check(not c.high_risk,"该区域与受保护控件重叠，不能添加。")
    action_id=uuid4().hex
    item=dict(id=action_id,scope=scope(profile),region=request.region,scan_id=grant.scan_id,
              box=list(box),name=name,size=list(grant.size),dpi=list(grant.dpi),
              custom_editor=grant.regions[request.region][2],focus_on_execute=True)
    spec=field_for(profile,item)
    updated=attach(profile,spec)
    path=binding_path(runtime,action_id)
    ledger.check_write()
    rect,point,hit=await asyncio.to_thread(target_snapshot,grant,request.region)
    if grant.stored:
        check(desktop_session.registered_profile(directory,profile.profile_id)==profile,
              "应用已被重新登记，请重新识别。")
    with _LOCK:
        check(get_offer(request.ticket,request.scan_id,request.region) is grant and grant.profile==profile)
        grant.used.add(request.region)
    try:
        rid="vfield_"+action_id
        receipt=dict(region=request.region,scan_id=grant.scan_id,operation="register",
                     dispatched=False,text_dispatched=False,focus_on_execute=True,
                     binding=intent.digest([scope(profile),name,box,rect,hit]))
        facts=evidence(rid,profile.profile_id,"FIELD_REGISTERED",app_type="desktop",refs=receipt)
        facts["action_id"]=action_id
        proof=ledger.seal(AuditBundle(run_id=rid,idempotency_key=rid,
            tool_name="desktop.visual.register",tier_used="Desktop_Registration",twin_verified=False,
            reconciliation_rate=None,outcome="FIELD_REGISTERED",evidence_v2=facts,
            approver_signature="user_selected_region"))
        check(proof.bundle_sha256,"文字框登记未能存证。没有点击或输入。")
        item.update(confirmed=True,audit=proof.bundle_sha256,hit_class=hit[2],hit_window=hit[0])
        atomic_write_json(path,item)
        if grant.stored:
            check(desktop_session.registered_profile(directory,profile.profile_id)==profile,
                  "应用配置已变化，未更新文字框。请重新识别。")
            register_desktop_profile(updated,persist_dir=directory)
        grant.profile=updated
    except Exception:
        with _LOCK:
            grant.used.discard(request.region)
        raise
    message="已记录位置，未点击。仅在实际执行填写时单击并核对焦点。"
    archive=ScanArchive(runtime,profile.profile_id,"field_registration")
    archive.publish(status="FIELD_REGISTERED",summary={"summary":f"{request.region} · {name} · "+message},
                    receipt=receipt,audit_sha256=proof.bundle_sha256)
    return dict(status="FIELD_REGISTERED",profile=updated.model_dump(),region=request.region,
                control=spec.model_dump(),stored=grant.stored,message=message,action_id=action_id,
                click_dispatched=False)
