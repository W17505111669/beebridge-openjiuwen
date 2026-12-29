"""Narrow desktop recognition rules, separate from policy and submission authority.

An accessible name is not an editable value. Only the checked layouts below
supply structural labels that the UI itself does not expose to Win32/UIA.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from .desktop_target import WindowRefused

HOURGLASS="18900a094a3d91ab911e878b862f5e082d109452ce27daa81a4e8d1e4f5938e0"
GREPWIN="005427905e8e1253f6a72dd4d9a2a956c6d87bac1642aff84921da8515082001"
NOTEPAD2="c6086336a827a9852ee5cf6f46ffb7b1fccf82f194132a0c8a217d1240654f9f"
_IMAGES={"hourglassportable.exe":HOURGLASS, "grepwin-x64-2.0.9_portable.exe":GREPWIN,
         "notepad2.exe":NOTEPAD2}
LINKED={"1029":("Create backup files",3),"1021":("Add to Presets",0),
        "1050":("Include binary files",3),"1049":("&Replace",0)}
_LABELS={
    "clock.title":"TitleTextBox","clock.duration":"TimerTextBox",
    "grep.directory":"Search in","grep.query":"Search for","grep.template":"Replace with / Capture format",
    "grep.comparison":"Size comparison","grep.limit":"Size limit (KB)","grep.files":"File Names match",
    "grep.excluded":"Exclude dirs (Regex)","grep.newer":"Newer than",
}


def reject_startup(title,nodes):
    """Recognize startup failures by title + static diagnostic, never user input."""
    from .desktop_adapter import control_kind
    text=" ".join(n.text for n in nodes if n.visible and control_kind(n.class_name) in ("static","label","tlabel"))
    caption=title.strip().casefold()
    if caption in {"error", "warning", "错误", "警告"} and re.search(
            r"\bfile not found\b|\bfailed to (?:load|open|read)\b.*\b(?:data|file|database)\b"
            r"|找不到文件|数据加载失败", text, re.I):
        raise WindowRefused("APP_STARTUP_BLOCKED", "目标软件无法加载所需数据文件，请核对原软件的启动目录和配套数据。")
    error=(caption.endswith(".exe - this application could not be started.") and
           "requires one of the following versions of the .NET Framework" in text or
           caption=="microsoft visual c++ runtime library" and "Runtime Error!" in text or
           caption=="exception on wm_create" and "DockingManager::init" in text or
           caption=="error" and "Program can not created your database file, or it is corrupt." in text)
    if error:
        raise WindowRefused("APP_STARTUP_BLOCKED","软件启动失败，请先解决原程序的启动错误，再选择业务窗口。")


def help_caption(value):
    return bool(re.fullmatch(r"Press\s+F1\s+for\s+help[.!]?|按\s*F1\s*(?:查看|获取)?帮助[。！]?",
                             value.strip(),re.IGNORECASE))


def label(node):
    return _LABELS.get(node.evidence_role)


def permits(nodes,goal,params):
    from .desktop_combo import NativeComboEdit
    roles={n.evidence_role for n in nodes if label(n)}
    if any(isinstance(n,NativeComboEdit) for n in nodes):
        allowed={"Search String","Replace with"}
    elif roles:
        allowed={"TitleTextBox","TimerTextBox"} if "clock.title" in roles else {"Search for"}
    else:
        return True
    return goal=="" and bool(params) and params.keys()<=allowed and all(
        type(v) is str and v.strip() and len(v)<=128 and v.isprintable() for v in params.values())


def annotate(nodes,hwnd,title,version):
    if not nodes or any(n.parent_id!=str(hwnd) or not n.visible or n.evidence_role for n in nodes):
        return
    ids={n.native_id:n for n in nodes}
    if len(ids)!=len(nodes) or len({n.control_id for n in nodes})!=len(nodes):
        return
    if version==HOURGLASS:
        spec={"TitleTextBox":("UIA:Edit",""),"TimerTextBox":("UIA:Edit",""),"StartButton":("UIA:Button","Start")}
        if (title!="Hourglass" or set(ids)!=set(spec) or any(
                not n.enabled or n.read_only or n.control_id!="uia:"+k or
                (n.class_name,n.text)!=spec[k] for k,n in ids.items())):
            return
        ids["TitleTextBox"].evidence_role="clock.title"
        ids["TimerTextBox"].evidence_role="clock.duration"
    elif version==GREPWIN and title.strip()=="grepWin :":
        expected={
            "Static":"1065 1004 1026 1027 1019 1041 1039 1020",
            "Button":"1064 1013 1024 1001 1002 1003 1061 1063 1042 1051 1053 1022 1078 1079 1080 1081 1066 1067 1071 1 1059 1060 1054 1029 1021 1050 1049",
            "ComboBox":"1007","Edit":"1012 1000 1023 1008 1043 1040","SysLink":"1052"}
        if {k:n.class_name for k,n in ids.items()}!={k:c for c,items in expected.items() for k in items.split()}:
            return
        disabled={"1007","1008","1040"}
        if not ids["1000"].text:
            disabled.update(LINKED)
        if any(n.read_only or (not n.enabled)!=(k in disabled)
               or (n.class_name=="Edit" and n.win_style & 0x820) for k,n in ids.items()):
            return
        text={"1065":"Press F1 for help","1026":"Search &for:","1027":"Replace with/\nCapture format:",
              "1019":"KB","1041":"Exclude dirs (Regex):","1079":"Newer than","1":"&Search",
              "1039":"File Names match:\nuse '|' to separate multiple text match patterns, prepen&d '-' to exclude"}
        if any(ids[k].text.replace("\r\n","\n")!=value for k,value in text.items()):
            return
        if any((ids[k].text,ids[k].win_style & 15)!=pair for k,pair in LINKED.items()):
            return
        for k in LINKED:
            ids[k].evidence_role="grep.link"
        for k,role in {"1012":"directory","1000":"query","1023":"template","1007":"comparison",
                       "1008":"limit","1040":"files","1043":"excluded","1079":"newer"}.items():
            ids[k].evidence_role="grep."+role


def image_version(backend,hwnd):
    try:
        pid=backend.window_process_id(hwnd)
        path=Path(backend._get_process_path(pid)).resolve(strict=True)
        expected=_IMAGES.get(path.name.casefold())
        if not expected:
            return
        with path.open("rb") as stream:
            if hashlib.file_digest(stream,"sha256").hexdigest()!=expected:
                return
        if backend.window_process_id(hwnd)==pid:
            return expected
    except (AttributeError,OSError,TypeError,ValueError):
        return


def review(backend,hwnd,nodes):
    if not any(n.native_id in {"TitleTextBox","TimerTextBox","1012"} for n in nodes):
        return
    version=image_version(backend,hwnd)
    if version:
        annotate(nodes,hwnd,backend._get_text(hwnd),version)


def query_transition(form, fresh):
    """A nonempty Search for entry enables precisely four inactive controls.

    Do not accept any additional changed frame, value, checked state or handle.
    """
    if not form.attempted or len(form.attempted)!=1 or set(form.approved)!=form.attempted:
        return False
    query,=form.attempted
    if (form.shape[query]["evidence_role"]!="grep.query" or form.original[query]!=""
            or not form.expected[query] or form.approved[query]!=form.expected[query]):
        return False
    changes={k:n for k,n in form.shape.items() if n["evidence_role"]=="grep.link"}
    if (len(changes)!=len(LINKED) or {n["native_id"] for n in changes.values()}!=set(LINKED)
            or any(n["enabled"] or not n["win_style"] & 0x08000000 for n in changes.values())):
        return False
    predicted=form.shape | {k:n|{"enabled":True,"win_style":n["win_style"] & ~0x08000000}
                            for k,n in changes.items()}
    return fresh==(predicted,form.expected,form.labels)
