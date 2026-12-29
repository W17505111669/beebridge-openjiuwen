"""Bounded editor search for a user-named rectangle. The containing page is never an input."""
from __future__ import annotations
import logging

from collections import deque
from time import monotonic

from . import desktop_region_probe as probe
from .desktop_adapter import _bbox_iou
from .desktop_cua_targets import Halt, require, safe_name

_EDITORS={"EditControl","DocumentControl"}
_ACTIONS={"ButtonControl","HyperlinkControl","MenuItemControl","CheckBoxControl",
          "RadioButtonControl","TabItemControl","ComboBoxControl","ListItemControl"}


class NoEditor(Halt):
    """No standalone editor. Only an explicitly registered, rechecked anchor may be probed."""


def _inside_candidate(bounds,box,point):
    """The named area can include padding around a smaller, single-line editor."""
    if min(bounds[2:])<=0 or min(box[2:])<=0:
        return False
    x,y,w,h=bounds
    middle=(x+w//2,y+h//2)
    if not probe._contains(box,middle):
        return False
    overlap=_bbox_iou(bounds,box)
    if probe._contains(bounds,point) and overlap>.20:
        return True
    # A nested text line must lie substantially inside the user-selected area.
    ax,ay,aw,ah=box
    shared=max(0,min(x+w,ax+aw)-max(x,ax))*max(0,min(y+h,ay+ah)-max(y,ay))
    return shared>=.85*w*h and w>=.30*aw and h>=.12*ah and overlap>=.08


def _nodes(auto,lease,point,child,end):
    """Look at the hit path first, then search both the child and the bound root."""
    # Do not follow a point into a covering program. A direct query can otherwise
    # return a text field in the workbench itself.
    try:
        if auto.WindowFromPoint(*point) in {child,lease.hwnd}:
            ctrl=auto.ControlFromPoint(*point)
            for _ in range(12):
                if not ctrl or monotonic()>=end:
                    break
                yield ctrl,"point"
                if int(ctrl.NativeWindowHandle or 0)==lease.hwnd:
                    break
                ctrl=ctrl.GetParentControl()
    except Exception:
        logging.getLogger(__name__).debug("Point lookup unavailable, trying the focused editor")
    try:
        focused=auto.GetFocusedControl()
        if focused and probe.editor_scope(focused,lease,child)[0]:
            yield focused,"focus"
    except Exception:
        logging.getLogger(__name__).debug("Focus lookup unavailable, scanning the bounded editor tree")
    pending=deque()
    for handle in dict.fromkeys((child,lease.hwnd)):
        if not handle:
            continue
        try:
            root=auto.ControlFromHandle(handle)
            if root:
                source="host_tree" if handle==child and child!=lease.hwnd else "tree"
                pending.append((root,0,source))
        except Exception:
            continue
    seen=set()
    visited=0
    while pending and visited<420 and monotonic()<end:
        ctrl,depth,source=pending.popleft()
        visited+=1
        try:
            rid=tuple(ctrl.GetRuntimeId() or ())
            ident=(int(ctrl.ProcessId or 0),rid)
            if rid and ident in seen:
                continue
            if rid:
                seen.add(ident)
            yield ctrl,source
            if depth>=32:
                continue
            child_node=ctrl.GetFirstChildControl()
            ranked=[]
            while child_node and len(ranked)<256 and visited<420 and monotonic()<end:
                visited+=1
                try:
                    rect=probe._geometry(child_node)
                    # Descend precise hit paths before broad panes and zero-size wrappers.
                    if min(rect[2:])<=0 or probe._contains(rect,point):
                        area=rect[2]*rect[3] if min(rect[2:])>0 else float("inf")
                        ranked.append((area,child_node))
                    elif child_node.ControlTypeName in _EDITORS:
                        yield child_node,source
                except Exception:
                    logging.getLogger(__name__).debug("Skipping an inaccessible UI Automation child")
                child_node=child_node.GetNextSiblingControl()
            for _,candidate in sorted(ranked,key=lambda pair:pair[0],reverse=True):
                pending.appendleft((candidate,depth+1,source))
        except Exception:
            continue


def find(auto,lease,point,box,child,*,diagnostic=None,timeout=1.5):
    """Return only an unambiguous, local editable element, never the last enclosing document."""
    end=monotonic()+timeout
    matches={}
    stats=diagnostic if diagnostic is not None else {}
    stats.update(visited=0,containers=0,editors=0,selected_area=list(box[2:]),ownership_checks=[])
    foreign=False
    blocked=False
    mismatch=False
    for ctrl,source in _nodes(auto,lease,point,child,end):
        stats["visited"]+=1
        check_protection=False
        try:
            kind=ctrl.ControlTypeName
            if kind not in _EDITORS|_ACTIONS:
                continue
            bounds=probe._geometry(ctrl)
            inside=probe._contains(bounds,point)
            if kind in _ACTIONS:
                if inside and probe.editor_scope(ctrl,lease,child,host_tree=source=="host_tree")[0]:
                    blocked=True
                continue
            if min(bounds[2:])<=0 or not _bbox_iou(bounds,box):
                continue
            fit=_inside_candidate(bounds,box,point)
            if not fit and kind=="DocumentControl" and inside and bounds[2]*bounds[3]>box[2]*box[3]:
                stats["containers"]+=1
                stats["outer_size"]=list(bounds[2:])
                continue
            if not fit:
                if inside:
                    mismatch=True
                continue
            check_protection=True
            accepted,relation=probe.editor_scope(ctrl,lease,child,host_tree=source=="host_tree")
            if len(stats["ownership_checks"])<12:
                stats["ownership_checks"].append(dict(source=source,same_pid=ctrl.ProcessId==lease.pid,
                                                      route=relation,accepted=accepted))
            if not accepted:
                foreign=True
                continue
            if (not ctrl.IsEnabled or ctrl.IsPassword or ctrl.IsOffscreen or
                    not safe_name(str(ctrl.AutomationId or "")) or not safe_name(str(ctrl.Name or ""))):
                blocked=True
                continue
            if not ctrl.IsKeyboardFocusable:
                if kind=="EditControl":
                    blocked=True
                continue
            runtime=tuple(ctrl.GetRuntimeId() or ())
            if not runtime:
                blocked=True
                continue
            vp=ctrl.GetPattern(auto.PatternId.ValuePattern)
            tp=ctrl.GetPattern(auto.PatternId.TextPattern) if vp is None else None
            if vp is not None and vp.IsReadOnly:
                blocked=True
                continue
            if vp is None and tp is None:
                continue
            score=(kind=="EditControl",inside)
            matches.setdefault((int(ctrl.ProcessId),runtime),(score,ctrl,source,bounds,relation))
        except Exception:
            if check_protection:
                blocked=True
            continue
    stats["editors"]=len(matches)
    stats["timed_out"]=monotonic()>=end
    stats["blocked"]=blocked
    stats["foreign"]=foreign
    stats["mismatch"]=mismatch
    require(not blocked,"登记位置命中按钮、受保护区域或不可编辑的控件，未输入。")
    if matches:
        best=max(v[0] for v in matches.values())
        chosen=[v for v in matches.values() if v[0]==best]
        require(len(chosen)==1,"登记区域内有多个候选编辑器，无法唯一确认。")
        _,ctrl,source,bounds,relation=chosen[0]
        stats["ownership"]=relation
        stats.update(source=source,editor_size=list(bounds[2:]),overlap=round(_bbox_iou(bounds,box),3))
        return ctrl
    if foreign:
        reasons={r["route"] for r in stats["ownership_checks"] if not r["accepted"]}
        if "unrelated_process" in reasons:
            raise Halt("编辑器进程与目标程序的父子关系未核实，未输入。")
        raise Halt("编辑器与登记窗口的归属链未核实，未输入。")
    require(not mismatch,"检测到的编辑器边界与登记区域不匹配，未输入。")
    if stats["containers"]:
        raise NoEditor("只识别到外层文档，尚未确认独立编辑器。")
    raise NoEditor("登记区域尚未确认独立编辑器。")
