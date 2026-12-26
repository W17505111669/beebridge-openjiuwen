"""Recognize only the native search histories in the reviewed Notepad2 Replace dialog."""
from __future__ import annotations

from collections import Counter
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace

from pathlib import Path

from . import legacy_observation
from .desktop_adapter import DesktopControlNode, _pair_neighbor_label


_CAPTIONS = {"100": "Search Strin&g:", "101": "Replace wit&h:"}


class _ComboBoxInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("rcItem", wintypes.RECT), ("rcButton", wintypes.RECT),
        ("stateButton", wintypes.DWORD), ("hwndCombo", wintypes.HWND),
        ("hwndItem", wintypes.HWND), ("hwndList", wintypes.HWND),
    ]


@dataclass(kw_only=True)
class NativeComboEdit(DesktopControlNode):
    # Form._read fingerprints both controls. Only the Edit owns the mutable value.
    container: DesktopControlNode
    owner_id: int


def _reviewed_owner(backend, hwnd):
    """Recheck binary, dialog and owner each time the form is read."""
    try:
        pid = backend.window_process_id(hwnd)
        if (not pid or Path(backend._get_process_path(pid)).name.casefold() != "notepad2.exe"
                or legacy_observation.image_version(backend, hwnd) != legacy_observation.NOTEPAD2
                or backend._get_class_name(hwnd) != "#32770" or backend._get_text(hwnd) != "Replace Text"
                or not backend.window_usable(hwnd)):
            return None
        matches = backend.matching_windows("^Replace Text$")
        owner = backend.owner_handle(hwnd)
        if (len(matches) == 1 and matches[0][:2] == (hwnd, "Replace Text") and owner and owner != hwnd
                and backend.window_process_id(owner) == pid and backend._get_class_name(owner) == "Notepad2"
                and backend.window_usable(owner) and not backend.owner_handle(owner)):
            return owner
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    return None


def _verified(backend, hwnd, combo, edit):
    if (combo.parent_id != str(hwnd) or edit.class_name != "Edit"
            or combo.win_style != 0x50010242  # reviewed CBS_DROPDOWN
            or edit.native_id != "1001" or edit.win_style != 0x50000380
            or combo.text != edit.text):
        return False
    for node in (combo, edit):
        if (not node.control_id.isdecimal() or int(node.control_id) in (0, hwnd)
                or not node.visible or not node.enabled or node.read_only or node.evidence_role):
            return False
    x, y, w, h = combo.screen_bbox
    ex, ey, ew, eh = edit.screen_bbox
    if not (0 < ew < w and 0 < eh <= h and x <= ex <= x + w - ew and y <= ey <= y + h - eh):
        return False
    parent, child = int(combo.control_id), int(edit.control_id)
    pid = backend.window_process_id(hwnd)
    if not pid or backend.window_process_id(parent) != pid or backend.window_process_id(child) != pid:
        return False
    info = _ComboBoxInfo(cbSize=ctypes.sizeof(_ComboBoxInfo))
    return (backend._user32.GetComboBoxInfo(wintypes.HWND(parent), ctypes.byref(info))
            and info.hwndCombo == parent and info.hwndItem == child)


def collapse_native_edits(backend, hwnd, nodes):
    """Keep uncertain or conflicting evidence intact for the ordinary form checks."""
    if not callable(getattr(getattr(backend, "_user32", None), "GetComboBoxInfo", None)):
        return nodes
    combos = [n for n in nodes if n.class_name == "ComboBox"]
    if len(combos) != 2 or {n.native_id for n in combos} != _CAPTIONS.keys():
        return nodes
    if len({n.control_id for n in nodes}) != len(nodes):
        return nodes
    labels = [n for n in nodes if n.class_name == "Static"]
    if (Counter(n.text for n in labels) != Counter(_CAPTIONS.values())
            or any(n.parent_id != str(hwnd) or n.native_id != "-1" or not n.visible or not n.enabled
                   or n.evidence_role or not n.control_id.isdecimal() for n in labels)):
        return nodes
    if any(n.class_name not in {"Static", "ComboBox", "Edit", "Button", "SysLink"}
           or (n.class_name != "Edit" and n.parent_id != str(hwnd)) for n in nodes):
        return nodes
    if sum(n.class_name == "Edit" for n in nodes) != 2:
        return nodes
    owner = _reviewed_owner(backend, hwnd)
    if not owner:
        return nodes
    merged = {}
    for combo in combos:
        expected = _CAPTIONS[combo.native_id].replace("&", "").rstrip(":")
        children = [n for n in nodes if n.parent_id == combo.control_id]
        if (len(children) != 1 or _pair_neighbor_label(combo, nodes) != expected
                or not _verified(backend, hwnd, combo, children[0])):
            return nodes
        merged[combo.control_id] = NativeComboEdit(**vars(children[0]), container=replace(combo, text=""),
                                                  owner_id=owner)
    return [merged.get(n.control_id, n) for n in nodes if n.parent_id not in merged]
