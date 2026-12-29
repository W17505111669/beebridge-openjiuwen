"""Rules for planning a desktop form before an input or a save is issued."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import re
import time
from typing import Any
import unicodedata

from .desktop_adapter import DesktopControlNode, _pair_neighbor_label, control_kind
from . import desktop_target

from .desktop_money import amount as amount, risk_reason as risk_reason, row_key as row_key
from .desktop_identity import Document, Option, changed_duplicates as changed_duplicates

_ROW = re.compile(r"(?:第)?(\d+)行|row(\d+)", re.I)
_ID = re.compile(r"单号|单据号|订单号|业务编号|申请编号|员工编号|单据编号|^(?:code|orderid|number|documentid|invoiceid|employeeno)$", re.I)


def normalized(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[\s_:*：]+", "", value).replace("第", "")


def policy_values(bindings, params):
    values = {}
    for key, val in params.items():
        name = bindings[key].label if key in bindings else key
        suffix = re.search(r"#\d+$", key)
        if suffix:
            name += suffix[0]
        unique = name
        i = 2
        while unique in values:
            unique = f"{name}#{i}"
            i += 1
        values[unique] = val
    return values


def protected(node: DesktopControlNode) -> bool:
    return (not getattr(node,"enabled",True) or not getattr(node,"visible",True)
            or bool(getattr(node,"read_only",False))
            or (control_kind(getattr(node, "class_name", "")) in {"edit","richedit","richedit20w","richedit20a","thunderrt6textbox"}
                and bool(getattr(node,"win_style",0) & 0x800)))


def switch_kind(n: DesktopControlNode) -> str:
    if control_kind(getattr(n, "class_name", "")) != "button":
        return ""
    style = n.win_style & 15
    return "check" if style in (2,3,5,6) else "radio" if style in (4,9) else ""


def checkbox(value: Any) -> bool | None:
    s = str(value).strip().casefold()
    if s in {"true","1","yes","是","选中","勾选","开"}:
        return True
    if s in {"false","0","no","否","取消","未勾选","关"}:
        return False
    return None


@dataclass
class Binding:
    key: str
    node: DesktopControlNode
    label: str
    kind: str = ""


def resolve(agent, controls, params):
    """Resolve the whole request, honoring same-label ordinals before making changes."""
    candidates = [(n,lbl,"") for n,lbl,enabled in agent._collect_input_candidates(controls)
                  if enabled and not protected(n) and lbl]
    for n in controls:
        kind = switch_kind(n)
        if kind and not protected(n):
            label = _pair_neighbor_label(n, controls) or n.text
            candidates.append((n,label,kind))
    candidates.sort(key=lambda item: tuple(getattr(item[0], "rel_bbox", (0,0))[1::-1]))
    blocked = protected_labels(controls)
    used = set()
    bindings = {}
    unresolved = []
    for key, value in params.items():
        base, sep, tail = key.rpartition("#")
        suffix = bool(sep and tail.isdigit() and base)
        name = normalized(base if suffix else key)
        ordinal = int(tail) if suffix and len(tail) < 6 else 1
        if not name or name in blocked or ordinal < 1 or (suffix and len(tail)>=6):
            unresolved.append(key)
            continue
        matches = [(n,label_text,k) for n,label_text,k in candidates if normalized(label_text)==name]
        if matches and all(k=="radio" for n,label_text,k in matches):
            matches = [(n,label_text,k) for n,label_text,k in matches if n.text.strip()==str(value).strip()]
        if not matches and not suffix and not any(ch.isdigit() for ch in name) and not re.search(r"[\u3400-\u9fff]", name):
            # Preserve the original English engineering aliases, never guess a row or ordinal.
            hits = [(n,label_text,k) for n,label_text,k in candidates if not k and not _ROW.search(normalized(label_text))
                    and agent._input_score(key,label_text) >= 0.35]
            if len(hits)==1:
                matches=hits
        if len(matches)<ordinal or (len(matches)>1 and not suffix and key+"#2" not in params):
            unresolved.append(key)
            continue
        n,label,kind=matches[ordinal-1]
        if n.control_id in used or (kind=="check" and checkbox(value) is None):
            unresolved.append(key)
            continue
        used.add(n.control_id)
        bindings[key]=Binding(key,n,label,kind)
    return bindings, unresolved


def protected_labels(controls):
    return {normalized(_pair_neighbor_label(n, controls) or n.text)
            for n in controls if protected(n) and control_kind(getattr(n, 'class_name', '')) in
            {"edit", "combobox", "uia:edit", "uia:combobox", "thunderrt6textbox"}}


def document(agent, hwnd, controls, profile_id):
    candidates = agent._collect_input_candidates(controls)
    ids = [(n,label) for n,label,on in candidates if on and _ID.search(normalized(label))]
    if len(ids) != 1:
        return None
    primary, label = ids[0]
    choices = []
    for node,key,enabled in candidates:
        if enabled and not protected(node) and control_kind(node.class_name) == "combobox" and key:
            choices.append(Option(key,node.control_id,"combo",node.text))
    for node in controls:
        if switch_kind(node)=="check" and not protected(node):
            key = _pair_neighbor_label(node,controls) or node.text
            state = checked(agent.backend,node)
            if key and state is not None:
                choices.append(Option(key,node.control_id,"check",str(state).lower()))
    identity = (agent._window_pid(hwnd),hwnd,profile_id,primary.control_id,label)
    return Document(identity, primary.text, tuple(choices))


def carried_fields(agent, hwnd, controls, params, bindings):
    """A fresh document must not inherit editable input from an earlier request."""
    candidates = agent._collect_input_candidates(controls)
    if not any(_ID.search(normalized(label)) or _ROW.search(normalized(label))
               for _,label,_ in candidates):
        return []
    ids = {b.node.control_id for b in bindings.values()}
    stale=[]
    previous = any(n.text and _ID.search(normalized(label)) for n,label,on in candidates if on)
    if previous:
        for node in controls:
            kind = switch_kind(node)
            if not kind or protected(node) or node.control_id in ids:
                continue
            label = _pair_neighbor_label(node, controls) or node.text
            if kind == "radio" and any(b.kind=="radio" and b.label==label for b in bindings.values()):
                continue
            if checked(agent.backend, node) is not False:
                stale.append(label)
    for node,label,enabled in candidates:
        if not enabled or protected(node) or node.control_id in ids:
            continue
        cls = control_kind(node.class_name)
        if cls in ("combobox","tcombobox","thunderrt6combobox"):
            if previous and node.text:
                stale.append(label)
            continue
        if cls.startswith("uia:"):
            from .desktop_auto_agent import _read_uia_values
            text=_read_uia_values(hwnd,{node.control_id}).get(node.control_id)
        elif cls in {"edit","richedit","richedit20w","richedit20a","thunderrt6textbox","tedit","qlineedit"}:
            text=node.text
        else:
            continue
        if text or text is None or _ID.search(normalized(label)):
            stale.append(label or node.control_id)
    return stale


def checked(backend, node):
    if not node.control_id.isdecimal() or not callable(getattr(backend,"_send_message",None)):
        return None
    target=wintypes.HWND(int(node.control_id))
    if not backend._user32.IsWindow(target) or not backend._user32.IsWindowEnabled(target):
        return None
    flag=int(backend._send_message(target,0x00F0,0,0))
    return bool(flag) if flag in (0,1) else None


def activate(backend, binding: Binding, value) -> bool:
    node=binding.node
    goal=checkbox(value) if binding.kind=="check" else True
    state=checked(backend,node)
    if state is None or goal is None:
        return False
    if state != goal:
        desktop_target.guard(backend, child=int(node.control_id))
        backend._send_message(wintypes.HWND(int(node.control_id)),0x00F5,0,0)
        # Dependent inputs may be recreated by the window's change handler.
        time.sleep(.3)
    return True


def combo_index(backend, node, value: str) -> int:
    if not node.control_id.isdecimal() or protected(node) or not hasattr(backend,"_user32"):
        return -1
    target=wintypes.HWND(int(node.control_id))
    text=ctypes.create_unicode_buffer(value)
    index = int(backend._send_message(target,0x0158,-1,ctypes.addressof(text)))  # CB_FINDSTRINGEXACT
    if index < 0:
        return -1
    # Search again from the first result. A unique hit wraps to the same index.
    # Do not choose arbitrarily between equal or case-equivalent entries.
    next_index = int(backend._send_message(target,0x0158,index,ctypes.addressof(text)))
    return index if index == next_index else -1


def invalid_choices(backend, bindings, values):
    return [key for key,b in bindings.items()
            if control_kind(getattr(b.node, "class_name", "")) == "combobox"
            and values[key] != "" and combo_index(backend,b.node,str(values[key]))<0]


def set_combo(backend, node, value: str) -> bool:
    """Use the exact list entry, then emit the native selection-changed notification."""
    index=combo_index(backend,node,value) if value else -1
    if protected(node) or not hasattr(backend,"_user32") or (index<0 and value):
        return False
    user32=backend._user32
    target=wintypes.HWND(int(node.control_id))
    desktop_target.guard(backend, child=int(node.control_id))
    send=backend._send_message
    if int(send(target,0x014E,index,0))!=index:
        return False
    user32.GetParent.restype=wintypes.HWND
    parent=user32.GetParent(target)
    if not parent:
        return False
    control_id=user32.GetDlgCtrlID(target)
    send(wintypes.HWND(parent),0x0111,(1<<16)|(control_id & 65535),int(node.control_id))
    time.sleep(.16)
    return int(send(target,0x0147,0,0))==index
