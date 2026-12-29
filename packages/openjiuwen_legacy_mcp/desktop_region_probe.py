"""Live interaction checks without steering the cursor, focusing, invoking, or editing anything."""
from __future__ import annotations
import logging

from collections import deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as WorkerTimeout
from threading import BoundedSemaphore, Event
from time import monotonic
import io

from PIL import Image, ImageChops

from . import desktop_target, desktop_uia

_PROBES=ThreadPoolExecutor(max_workers=2,thread_name_prefix="region-hit")
_SLOTS=BoundedSemaphore(2)
_ROLES={"EditControl":"input","DocumentControl":"input","ComboBoxControl":"choice",
        "ButtonControl":"action","CheckBoxControl":"choice","RadioButtonControl":"choice",
        "ListItemControl":"choice","MenuItemControl":"action","TabItemControl":"action",
        "HyperlinkControl":"action","DataGridControl":"grid","ListControl":"grid",
        "TreeItemControl":"choice","CustomControl":"unknown"}
_PATTERNS=("Value","Invoke","Toggle","ExpandCollapse","SelectionItem","RangeValue","Scroll","Text")


def _contains(box,point):
    x,y,w,h=box
    return x<=point[0]<x+w and y<=point[1]<y+h


def _geometry(ctrl):
    rect=ctrl.BoundingRectangle
    return int(rect.left),int(rect.top),int(rect.right-rect.left),int(rect.bottom-rect.top)


def _belongs(ctrl,lease):
    for _ in range(30):
        if not ctrl:
            return False
        if int(ctrl.NativeWindowHandle or 0)==lease.hwnd:
            return int(ctrl.ProcessId)==lease.pid
        ctrl=ctrl.GetParentControl()
    return False


def _renderer_process(pid,root):
    """UI Automation providers can be hosted by descendants of the window's process."""
    if pid==root:
        return True
    if pid<=0 or root<=0:
        return False
    try:
        import psutil
        current=psutil.Process(pid)
        for parent in current.parents()[:32]:
            if parent.pid==root:
                return current.is_running() and parent.is_running()
    except Exception:
        return False  # Process identity could not be established.
    return False


def editor_scope(ctrl,lease,child,*,host_tree=False):
    """Require OS ownership and UIA ancestry. An unrelated window of the same app is not enough."""
    pid=int(ctrl.ProcessId or 0)
    same=pid==lease.pid
    if not same and not _renderer_process(pid,lease.pid):
        return False,"unrelated_process"
    be=getattr(lease,"backend",None)
    native_child=bool(be and child and child!=lease.hwnd and
                      be.window_process_id(child)==lease.pid and be.writable_child(lease.hwnd,child))
    element=ctrl
    for _ in range(96):
        if element is None:
            break
        handle=int(element.NativeWindowHandle or 0)
        if handle==lease.hwnd:
            if int(element.ProcessId or 0)!=lease.pid and not native_child:
                return False,"wrong_root"
            if same:
                return True,"window"
            # A renderer may expose no HWND on its intermediate ancestors. In this case
            # also require the candidate to originate from the selected native child's tree.
            if native_child and (host_tree or int(element.ProcessId or 0)==lease.pid):
                return True,"renderer_root"
            return False,"unverified_host"
        if handle:
            if not be or not be.writable_child(lease.hwnd,handle):
                return False,"different_window"
            if native_child and handle==child:
                return True,"native_host" if same else "renderer_host"
        try:
            element=element.GetParentControl()
        except Exception:
            break
    # Raw providers sometimes return an incomplete upward path. The downward traversal
    # must start at the very hit HWND, never a global point or the focused application.
    if host_tree and native_child:
        return True,"host_tree" if same else "renderer_tree"
    return False,"ancestry_incomplete"


def _deep_at(auto,lease,point,end):
    """Search the bound root directly when the workbench or a popup covers the screen point."""
    root=auto.ControlFromHandle(lease.hwnd)
    work=deque([(root,0)])
    visits=0
    best=None
    while work and visits<240 and monotonic()<end:
        ctrl,level=work.popleft()
        visits+=1
        if not ctrl:
            continue
        try:
            bounds=_geometry(ctrl)
            if level and min(bounds[2:])>0 and not _contains(bounds,point):
                continue
            if level and ctrl.ControlTypeName in _ROLES and _contains(bounds,point):
                best=ctrl
            if level<18:
                work.extend((child,level+1) for child in ctrl.GetChildren()[:160])
        except Exception:
            continue
    return best


def _uia(auto,lease,point,box,covered,end):
    from .desktop_adapter import _bbox_iou
    ctrl=_deep_at(auto,lease,point,end) if covered else auto.ControlFromPoint(*point)
    for _ in range(8):
        if not ctrl or monotonic()>=end:
            return None
        if ctrl.ControlTypeName in _ROLES and _bbox_iou(_geometry(ctrl),box)>=.28:
            break
        ctrl=ctrl.GetParentControl()
    else:
        return None
    native=0
    try:
        from .desktop_context_click import locate
        native=locate(lease,point)[0]
    except Exception:
        native = 0  # Require the UIA ownership check without a native handle.
    owner,relation=editor_scope(ctrl,lease,native)
    if not owner:
        return None
    bounds=_geometry(ctrl)
    if not _contains(bounds,point):
        return None
    proof=dict(via="UIA",kind=_ROLES[ctrl.ControlTypeName],patterns=[],clickable=False,ownership=relation)
    if not ctrl.IsEnabled or ctrl.IsOffscreen or ctrl.IsPassword:
        return dict(proof,status="disabled"),None
    for name in _PATTERNS:
        pattern=ctrl.GetPattern(getattr(auto.PatternId,name+"Pattern"))
        if pattern is not None:
            if name in {"Value","RangeValue"} and pattern.IsReadOnly:
                continue
            proof["patterns"].append(name)
    if covered:
        # Structure found through the target's own tree does not prove it can receive the click.
        return dict(proof,status="occluded"),None
    # Verify the point advertised by the provider with an independent element-from-point read.
    runtime=tuple(ctrl.GetRuntimeId() or ())
    if runtime:
        try:
            cx,cy,valid=ctrl.GetClickablePoint()
            if valid and _contains(bounds,(cx,cy)) and _contains(box,(cx,cy)):
                same=auto.ControlFromPoint(cx,cy)
                proof["clickable"]=bool(same and int(same.ProcessId)==int(ctrl.ProcessId)
                                        and tuple(same.GetRuntimeId() or ())==runtime)
        except Exception:
            proof["clickable"] = False
    actionable=bool(set(proof["patterns"])-{"Text"}) and bool(runtime)
    proof["status"]="supported" if actionable else "no_pattern"
    return proof,(runtime,bounds,ctrl.ControlTypeName)


def _native(gui,process,lease,child,point,box):
    from .desktop_adapter import _bbox_iou, control_kind, _DESKTOP_INPUT_CLASSES, _DESKTOP_BUTTON_CLASSES
    if (not child or child==lease.hwnd or not gui.IsChild(lease.hwnd,child)
            or process.GetWindowThreadProcessId(child)[1]!=lease.pid):
        return None
    cls=control_kind(gui.GetClassName(child))
    if cls not in _DESKTOP_INPUT_CLASSES|_DESKTOP_BUTTON_CLASSES:
        return None
    left,top,right,bottom=gui.GetWindowRect(child)
    bounds=(left,top,right-left,bottom-top)
    if _bbox_iou(bounds,box)<.28 or not _contains(bounds,point):
        return None
    kind="action" if cls in _DESKTOP_BUTTON_CLASSES else "choice" if cls.endswith("combobox") else "input"
    proof=dict(via="Win32",kind=kind,patterns=[])
    style=gui.GetWindowLong(child,-16)
    if (not gui.IsWindowVisible(child) or not gui.IsWindowEnabled(child)
            or (kind=="input" and style & (0x20|0x800))):
        return dict(proof,status="disabled"),None
    px,py=point
    if not (-32768<=px<=32767 and -32768<=py<=32767):
        return None
    packed=((py&65535)<<16)|(px&65535)
    # WM_NCHITTEST and WM_GETDLGCODE are queries. No clicks, WM_COMMAND, keys or text.
    hit=gui.SendMessageTimeout(child,0x0084,0,packed,0x0002,180)[1]
    if hit!=1:
        return dict(proof,status="no_pattern"),None
    proof["patterns"].append("HTCLIENT")
    code=gui.SendMessageTimeout(child,0x0087,0,0,0x0002,180)[1]
    if code:
        proof["patterns"].append("DialogCode")
    proof["status"]="supported" if code else "no_pattern"
    return proof,(child,bounds,cls)


def _once(gui,process,auto,lease,point,box,end):
    child=gui.WindowFromPoint(point)
    covered=not child or (child!=lease.hwnd and not gui.IsChild(lease.hwnd,child))
    if not covered and process.GetWindowThreadProcessId(child)[1]!=lease.pid:
        covered=True
    if auto:
        try:
            answer=_uia(auto,lease,point,box,covered,end)
            if answer:
                return answer
        except Exception:
            logging.getLogger(__name__).debug("UIA probe unavailable, checking the native target")
    if not covered:
        answer=_native(gui,process,lease,child,point,box)
        if answer:
            return answer
    return dict(status="occluded" if covered else "no_target"),None


def _worker(scan,be,hwnd,rect,targets,end,stop):
    from contextlib import ExitStack
    import win32gui as gui
    import win32process as process
    checks={}
    with ExitStack() as stack:
        auto=desktop_uia.auto
        if auto:
            try:
                stack.enter_context(auto.UIAutomationInitializerInThread())
            except Exception:
                auto=None
        scan.check(be,hwnd,rect)
        for key,normalized in targets:
            if stop.is_set() or monotonic()>=end:
                break
            lease=scan.lease
            lease.check(hwnd,rescan=False)
            if be._window_rect(hwnd)!=rect:
                raise desktop_target.WindowRefused("WINDOW_CHANGED","现场复核时窗口位置已改变。")
            wx,wy,ww,wh=rect
            x,y,w,h=normalized
            box=(round(wx+ww*x),round(wy+wh*y),max(1,round(ww*w)),max(1,round(wh*h)))
            point=(box[0]+box[2]//2,box[1]+box[3]//2)
            if not _contains(rect,point):
                checks[key]=dict(status="out_of_scope")
                continue
            try:
                first,identity=_once(gui,process,auto,lease,point,box,min(end,monotonic()+.45))
                if first["status"]!="supported":
                    checks[key]=dict(first,reads=1)
                    continue
                if stop.is_set() or monotonic()>=end:
                    break
                lease.check(hwnd,rescan=False)
                second,other=_once(gui,process,auto,lease,point,box,min(end,monotonic()+.45))
                stable=bool(identity and other==identity and first==second)
                checks[key]=dict(first,reads=2,status="supported" if stable else "unstable")
            except desktop_target.WindowRefused:
                raise
            except Exception:
                checks[key]=dict(status="unavailable")
        scan.check(be,hwnd,rect)
    return checks


def current_targets(scan,be,hwnd,rect,probes,original):
    """A window can show a different page without moving. Recheck each crop before hit-testing."""
    scan.check(be,hwnd,rect)
    try:
        png,observed=be.capture_window_png(hwnd)
        if observed!=rect:
            raise desktop_target.WindowRefused("WINDOW_CHANGED","现场验证期间窗口范围已改变。")
        scan.check(be,hwnd,rect)
        current=[]
        with Image.open(io.BytesIO(original)) as first, Image.open(io.BytesIO(png)) as second:
            for row,item in probes:
                x,y,w,h=item["pixels"]
                edges=(x,y,x+w,y+h)
                a=first.crop(edges).convert("RGB").resize((64,48))
                b=second.crop(edges).convert("RGB").resize((64,48))
                hist=ImageChops.difference(a,b).convert("L").histogram()
                changed=sum(hist[18:])/(64*48)
                if first.size!=second.size or changed>.045:
                    row["probe"]=dict(status="changed",target=item["id"])
                else:
                    current.append((row,item))
        return current
    except desktop_target.WindowRefused as exc:
        if exc.status not in {"IMAGE_CAPTURE_FAILED","IMAGE_BLANK","IMAGE_SCOPE_DENIED"}:
            raise
    except (OSError,ValueError,RuntimeError,Image.DecompressionBombError):
        logging.getLogger(__name__).debug("Visual probe could not compare the captures")
    for row,item in probes:
        row["probe"]=dict(status="capture_failed",target=item["id"])
    return []


def verify_targets(scan,be,hwnd,rect,probes,deadline,original):
    """Bound all COM/Win32 probes together; a slow provider cannot block the form indefinitely."""
    if deadline<=monotonic():
        for row,item in probes:
            row["probe"]=dict(status="timeout",target=item["id"])
        return
    probes=current_targets(scan,be,hwnd,rect,probes,original)
    if not probes:
        return
    end=min(deadline,monotonic()+5.0)
    targets=[(row["id"],tuple(item["box"])) for row,item in probes]
    stop=Event()
    results={}
    fallback="unavailable"
    if end>monotonic() and _SLOTS.acquire(blocking=False):
        try:
            job=_PROBES.submit(_worker,scan,be,hwnd,rect,targets,end,stop)
        except Exception:
            _SLOTS.release()
        else:
            job.add_done_callback(lambda _: _SLOTS.release())
            try:
                results=job.result(timeout=max(0,end-monotonic())+.2)
                fallback="timeout"
            except WorkerTimeout:
                fallback="timeout"
            except desktop_target.WindowRefused:
                raise
            except Exception:
                fallback="unavailable"
            finally:
                stop.set()
                job.cancel()
    scan.check(be,hwnd,rect)
    for row,item in probes:
        row["probe"]=dict(results.get(row["id"],dict(status=fallback)),target=item["id"])
