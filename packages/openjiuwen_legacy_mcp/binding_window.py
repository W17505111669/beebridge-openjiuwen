"""Read-only binding inspection and a narrowly reviewed Win32 text adapter.

The trusted manifest is provisioned offline, never by the console profile API.
It describes a single-account shipping form whose entire independent journal
is visible in a read-only Edit. Only the nominated user may save or discard.
"""
from __future__ import annotations

from collections import Counter
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import re

import psutil

from . import desktop_session, desktop_target, desktop_outcome, intent
from .desktop_fields import normalized
from .control_snapshot import describe_controls
from .desktop_adapter import Win32DesktopBackend, control_kind, inspect_controls_hybrid
from .field_binding import Refused, Sheet, sensitive_label


def parse_evidence(text, fields):
    # Count is supplied by the independent query view. A clipped view is unknown.
    lines = text.splitlines()
    if not lines or len(text) > 32000 or str(len(lines) - 1) != lines[0]:
        raise Refused("RECHECK_REQUIRED")
    result = []
    for line in lines[1:]:
        status, *values = line.split("|")
        if (status not in ("SAVED", "DISCARDED") or len(values) != len(fields)
                or not all(v.strip() for v in values)):
            raise Refused("RECHECK_REQUIRED")
        result.append((status, dict(zip(fields, values, strict=True))))
    return result


def _describe(nodes):
    rows = describe_controls(nodes)
    counts = Counter(row["native_id"] for row in rows)
    locations = {}
    result = []
    for i, row in enumerate(rows):
        cid = row["native_id"]
        kind = control_kind(row["class_name"])
        if row["role"] == "summary":
            continue
        role = row["role"]
        if role in {"check","radio"}:
            role = "input"
        if role == "unknown":
            continue  # unclassified containers are never in the reviewed shape
        if role == "input" and row["issue"]:
            role = "unknown"
        if role != "environment" and (row["read_only"] or not row["enabled"] or not row["visible"]):
            role = "readonly"
        stable = (re.fullmatch("[1-9][0-9]{0,4}", cid) and cid != row["control_id"] and counts[cid] == 1)
        key = "n" + cid if stable else "view" + str(i)
        locations[key] = nodes[i]
        result.append(dict(key=key, kind=kind, label=row["label"], role=role,
                           box=list(row["rel_bbox"]), detail=row["issue"] or row["label_source"]))
    return result, locations


def validate_layout(layout):
    """Accept a bounded, independently approved text form. Order is journal order."""
    try:
        if set(layout) != {"inputs","document","history","fixed"}:
            raise ValueError()
        fields = layout["inputs"]
        labels = dict(fields)
        fixed = layout["fixed"]
        document, history = layout["document"], layout["history"]
        ids = [*labels, *fixed, history]
        names = [*labels.values(), *(caption for _,caption in fixed.values())]
        if (not 1 <= len(fields) == len(labels) <= 32 or not isinstance(fields,list)
                or not isinstance(fixed,dict) or len(fixed) > 128 or document not in labels
                or len(set(ids)) != len(ids) or any(not re.fullmatch("[1-9][0-9]{0,4}", k) for k in ids)
                or len({normalized(x) for x in labels.values()}) != len(labels)
                or any(not isinstance(x,str) or not x.isprintable() or not x.strip() or len(x)>64
                       or sensitive_label(x)
                       for x in names)
                or any(kind not in {"static","button"} for kind,_ in fixed.values())
                or not desktop_outcome.business_id({labels[document]:"probe"})
                or any(desktop_outcome.business_id({label:"probe"}) for k,label in fields if k!=document)):
            raise ValueError()
        return "n"+document, ["n"+k for k in labels], "n"+history
    except (TypeError,KeyError,ValueError,AttributeError) as exc:
        raise Refused("NOT_ELIGIBLE") from exc


def _reviewed_layout(backend, hwnd, nodes, locations, layout):
    """Prove complete editable scope, rather than filtering out unexplained edits."""
    expected = dict(layout["inputs"])
    captions = layout["fixed"]
    by_id = {n.native_id:n for n in nodes}
    expected_ids = set(expected) | set(captions) | {layout["history"]}
    if len(nodes) != len(expected_ids) or by_id.keys() != expected_ids:
        return False
    children = set()
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    backend._user32.EnumChildWindows(wintypes.HWND(hwnd),
                                     callback(lambda h, _: children.add(str(h)) is None), 0)
    if children != {n.control_id for n in nodes}:
        return False
    for key, n in by_id.items():
        if not (n.visible and n.enabled and n.parent_id == str(hwnd)):
            return False
        kind = n.class_name.casefold()
        if key in captions:
            if [kind,n.text] != captions[key] or (kind=="button" and n.win_style & 0xf not in (0,1)):
                return False
        elif (kind != "edit" or n.read_only != (key == layout["history"]) or n.win_style & 0x20
              or bool(n.win_style & 0x800) != (key == layout["history"])
              or locations.get("n" + key) is not n):
            return False
    return True


def _native_value(backend, node):
    # Confirm the full length as well as content. An unavailable Edit must
    # never be interpreted as a blank order.
    handle = wintypes.HWND(int(node.control_id))
    send = backend._send_message
    size = send(handle, 0x000E, 0, 0)
    if not 0 <= size <= 32000:
        raise Refused("TARGET_CHANGED")
    buf = ctypes.create_unicode_buffer(size + 2)
    seen = send(handle, 0x000D, size + 2, ctypes.addressof(buf))
    if seen != size or buf.value != node.text:
        raise Refused("TARGET_CHANGED")
    return buf.value


class _BoundedBackend(Win32DesktopBackend):
    """An unresponsive window cannot retain the fill-only lease indefinitely."""
    def __init__(self):
        super().__init__()
        send = self._user32.SendMessageTimeoutW
        send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                         wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        send.restype = ctypes.c_ssize_t
        self.timeout = False

        def bounded(hwnd, msg, w, lparam):
            result = ctypes.c_size_t()
            if self.timeout or not send(hwnd,msg,w,lparam,0x23,1500,ctypes.byref(result)):
                # EnumWindows callbacks cannot propagate Python exceptions.
                self.timeout = True
                return 0
            return ctypes.c_ssize_t(result.value).value
        self._send_message = bounded


class BindingWindow:
    def __init__(self, directory: Path, profiles: Path):
        self.directory = directory
        self.profiles = profiles
        self.backend = _BoundedBackend()

    def observe(self, profile_id, title_regex):
        profile = desktop_session.registered_profile(self.profiles, profile_id)
        if not profile or profile.profile_id != profile_id or not profile.executable_name:
            raise Refused("TARGET_CHANGED")
        be = self.backend
        lease = desktop_target.WindowLease.capture(be, title_regex)
        hwnd, pid = lease.hwnd, lease.pid
        application = desktop_session.application(be, pid, lease.title, profile)
        proc = psutil.Process(pid)
        path = Path(proc.exe()).resolve(strict=True)
        if path.name.casefold() != profile.executable_name.casefold():
            raise Refused("TARGET_CHANGED")
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        nodes, _ = inspect_controls_hybrid(be, hwnd, be._window_rect(hwnd))
        controls, locations = _describe(nodes)
        lease.check()
        reasons = []
        trusted = self.directory / "desktop_fill_trust" / (digest + ".json")
        rule = json.loads(trusted.read_text("utf8")) if trusted.is_file() and not trusted.is_symlink() else {}
        document, values, evidence, handles = "", {}, [], {}
        layout = rule.get("layout") if isinstance(rule,dict) else None
        if (not layout or rule != dict(adapter="counted-native-v1", executable=str(path),
                profile_id=profile_id, sha256=digest, no_autosave=True, independent_history=True,
                single_owner=True, title=lease.title, layout=layout)
                or any(rule[k] is not True for k in ("no_autosave","independent_history","single_owner"))):
            reasons.append("UNSUPPORTED")
        else:
            doc, keys, query = validate_layout(layout)
            labels = {c["key"]:c["label"] for c in controls if c["role"] == "input"}
            if (profile.high_risk_actions or profile.high_risk_threshold_field
                    or any(c.high_risk and c.action=="set_text" for c in profile.controls)
                    or be.last_disabled_skipped or not _reviewed_layout(be,hwnd,nodes,locations,layout)):
                reasons.append("PROTECTED")
            elif labels != {"n"+cid:label for cid,label in layout["inputs"]}:
                reasons.append("UNMAPPED")
            else:
                document = doc
                values = {k:_native_value(be, locations[k]) for k in keys}
                evidence = parse_evidence(_native_value(be, locations[query]), keys)
                handles = {k:int(locations[k].control_id) for k in keys}
                handles.update(hwnd=hwnd, pid=pid, started=proc.create_time())
        if any(c["role"] == "unknown" for c in controls) and "UNMAPPED" not in reasons:
            reasons.append("UNMAPPED")
        lease.check()
        if be.timeout:
            raise Refused("TARGET_CHANGED")
        instance = intent.digest([hwnd, pid, proc.create_time(), lease.title,
                                  sorted((n.control_id,n.parent_id,n.native_id,n.win_style) for n in nodes)])
        return Sheet(profile_id, title_regex, lease.title, application, instance,
                     intent.digest([profile.model_dump(mode="json"), digest, rule]), controls,
                     values, document, evidence, reasons, handles)

    def write(self, sheet, key, value):
        """Send text only to the exact, still writable native Edit. No focus or click."""
        be, h = self.backend, sheet.handles
        lease = desktop_target.WindowLease.capture(be, sheet.pattern)
        child = h[key]
        if (lease.hwnd != h["hwnd"] or lease.pid != h["pid"] or lease.title != sheet.title
                or psutil.Process(lease.pid).create_time() != h["started"]
                or not be.writable_child(lease.hwnd, child)
                or be.window_process_id(child) != lease.pid or be._get_class_name(child).lower() != "edit"
                or "n" + str(be._user32.GetDlgCtrlID(wintypes.HWND(child))) != key
                or be._user32.GetWindowLongW(wintypes.HWND(child), -16) & 0x820
                or be._get_text(child) != "" or be.timeout):
            raise Refused("TARGET_CHANGED")
        buffer = ctypes.create_unicode_buffer(value)
        if not be._send_message(wintypes.HWND(child), 0x000C, 0, ctypes.addressof(buffer)):
            raise Refused("RECHECK_REQUIRED")
