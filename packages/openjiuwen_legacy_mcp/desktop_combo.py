"""Bind native dropdowns as one logical field. Only reviewed history edits allow free text."""
from __future__ import annotations

from collections import Counter
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace

from pathlib import Path

from . import legacy_observation
from .desktop_adapter import DesktopControlNode, _pair_neighbor_label, control_kind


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


@dataclass(kw_only=True)
class SelectionCombo(DesktopControlNode):
    # The parent owns the selection. Preserve child identity and geometry in the form digest.
    embedded: DesktopControlNode


def public_options(options):
    """Keep customer names, account identifiers and arbitrary list data out of profiles."""
    choices = {s.casefold() for s in options}
    categories = {"yes", "no", "true", "false", "是", "否", "male", "female", "other", "m", "f",
                  "男", "女", "其他", "none", "unknown", "n/a", "unspecified", "select", "请选择", ""}
    if 2 <= len(options) <= 12 and len(choices) == len(options) and choices <= categories:
        return [s for s in options if s]
    return []


def selection_options(backend, root, node):
    from .desktop_register import native_reader
    try:
        with native_reader(backend, root) as reader:
            child = int(node.control_id)
            reader._guard(root, child)
            if not 2 <= reader._send(child, 0x146) <= 12:
                return []
            value, options = reader._combo(child, node.win_style)
            return public_options(options) if value == node.text else []
    except Exception:
        return []


def _valid_choices(current, options):
    from .nocode_native import _sensitive
    return (0 < len(options) <= 256 and (not current or current in options)
            and all(isinstance(v, str) and 0 < len(v) <= 256 and v == v.strip()
                    and v.isprintable() and not _sensitive(v) for v in options)
            and len({v.casefold() for v in options}) == len(options))


def native_options(lease, node):
    """Read the original Win32 combo without expanding, focusing or selecting it."""
    from .desktop_register import native_reader
    child = int(node.control_id)
    with native_reader(lease.backend, lease.hwnd) as reader:
        reader._guard(lease.hwnd, child)
        if (reader.gui.GetClassName(child) != node.class_name
                or reader.gui.GetWindowLong(child, -16) & 0xffff != node.win_style & 0xffff):
            raise ValueError("changed")
        count = reader._send(child, 0x146)
        if count < 1:
            return None
        if count > 256:
            raise ValueError("oversize")
        result = reader._combo(child, node.win_style)
        reader._guard(lease.hwnd, child)
        if len(result[1]) != count:
            raise ValueError("changed")
        return result


def uia_options(ctrl, pid):
    """UIA must independently declare every position, size and selection."""
    if (not ctrl or ctrl.ControlTypeName != "ComboBoxControl" or ctrl.ProcessId != pid
            or ctrl.IsPassword or ctrl.IsOffscreen or not ctrl.IsEnabled):
        return None
    parts = ctrl.GetChildren()
    lists = [c for c in parts if c.ControlTypeName == "ListControl"]
    if lists:
        if (len(lists) != 1 or lists[0].ProcessId != pid or lists[0].IsPassword
                or any(c.ControlTypeName == "ListItemControl" for c in parts)):
            return None
        parts = lists[0].GetChildren()
    items = [c for c in parts if c.ControlTypeName == "ListItemControl"]
    if not 0 < len(items) <= 256:
        return None
    current, options = "", []
    for position, item in enumerate(items, 1):
        if (item.ProcessId != pid or item.IsPassword or item.GetPropertyValue(30152) != position
                or item.GetPropertyValue(30153) != len(items)):
            return None
        choice = item.GetPattern(10010)  # SelectionItem
        if not choice or type(choice.IsSelected) is not bool:
            return None
        options.append(item.Name)
        if choice.IsSelected:
            if current:
                return None
            current = item.Name
    if _valid_choices(current, options):
        return current, tuple(options)
    return None


def _accessible(lease, node):
    from . import desktop_uia
    auto = desktop_uia.auto
    if not auto:
        return None
    with auto.UIAutomationInitializerInThread():
        if node.control_id.isdecimal():
            child = int(node.control_id)
            ctrl = auto.ControlFromHandle(child)
            if not ctrl or ctrl.NativeWindowHandle != child:
                return None
        else:
            aid = node.control_id.removeprefix("uia:")
            if not aid or aid.startswith("unbound:"):
                return None
            ctrl = desktop_uia._find_best_uia_control(
                auto.ControlFromHandle(lease.hwnd), frozenset({"ComboBoxControl"}), "", aid)
            if not ctrl or ctrl.AutomationId != aid or ctrl.Name != node.text:
                return None
        first = uia_options(ctrl, lease.pid)
        if first and first == uia_options(ctrl, lease.pid):
            return first
        return None


def read_choices(lease, profile, connection):
    """Ephemeral, authenticated UI response. Never attach values to the persisted profile."""
    from .desktop_adapter import inspect_controls_hybrid
    from .desktop_fields import protected, normalized
    from .field_binding import sensitive_label
    from .desktop_target import WindowRefused
    specs = [c for c in profile.controls if c.control_type == "ComboBox" and c.action == "set_text"]
    if not specs:
        return []
    be, root = lease.backend, lease.hwnd
    def scan():
        lease.check()
        if any(c.automation_id.startswith("uia:") for c in specs):
            return inspect_controls_hybrid(be, root, be._window_rect(root))[0]
        return collapse_native_edits(be, root, be.inspect_controls(root))
    controls = scan()
    result = []
    budget = 4096
    for spec in specs:
        row = dict(key=spec.field_key, source="unavailable", complete=False, options=[], current=None)
        result.append(row)
        matches = [n for n in controls if n.control_id == spec.automation_id]
        if (len(matches) != 1 or spec.high_risk or sensitive_label(spec.control_name)
                or not spec.control_name or budget <= 0):
            continue
        node, = matches
        kind = control_kind(node.class_name)
        if (kind not in ("combobox", "uia:combobox") or protected(node) or node.evidence_role
                or normalized(_pair_neighbor_label(node, controls) or "") != normalized(spec.control_name)
                or (kind == "combobox" and (not node.control_id.isdecimal()
                    or not be.writable_child(root, int(node.control_id))))):
            continue
        try:
            supplied = connection.options(spec.control_name) if connection else ()
            pair = None
            if supplied and kind == "combobox":
                source, pair = "API", (node.text, supplied)
            elif kind == "combobox":
                source, pair = "Win32", native_options(lease, node)
                if pair and pair != native_options(lease, node):
                    continue
            if not pair:
                source, pair = "UIA", _accessible(lease, node)
            if not pair:
                continue
            current, items = pair
            if (not _valid_choices(current, items) or (kind == "combobox" and current != node.text)
                    or len(items) > budget or (supplied and set(supplied) != set(items))):
                continue
            budget -= len(items)
            row.update(source=source, complete=True, options=list(items), current=current)
        except WindowRefused:
            raise
        except Exception:
            # Provider failure cannot authorize an edit or expose a partial catalog.
            continue
    if controls != scan():
        raise WindowRefused("WINDOW_CHANGED", "读取选项时窗口内容发生变化，请重新识别。")
    return result


def _selections(backend, hwnd, nodes):
    """Do not expose the editable child of a populated native list as a second input."""
    if len({n.control_id for n in nodes}) != len(nodes):
        return nodes
    merged, covered = {}, set()
    for combo in nodes:
        if (control_kind(combo.class_name) != "combobox" or not combo.win_style & 3 == 2
                or combo.win_style & 0x30 or not combo.control_id.isdecimal()):
            continue
        children = [n for n in nodes if n.parent_id == combo.control_id]
        if len(children) != 1:
            continue
        edit, = children
        if (control_kind(edit.class_name) != "edit" or edit.win_style & (4 | 0x20 | 0x800)
                or edit.text != combo.text or any(not n.control_id.isdecimal() or not n.enabled
                or not n.visible or n.evidence_role or n.read_only for n in (combo, edit))):
            continue
        parent, child = int(combo.control_id), int(edit.control_id)
        x, y, w, h = combo.screen_bbox
        ex, ey, ew, eh = edit.screen_bbox
        if not (0 < ew < w and 0 < eh <= h and x <= ex <= x + w - ew and y <= ey <= y + h - eh):
            continue
        info = _ComboBoxInfo(cbSize=ctypes.sizeof(_ComboBoxInfo))
        target = wintypes.HWND(parent)
        if not (backend._user32.GetComboBoxInfo(target, ctypes.byref(info))
                and info.hwndCombo == parent and info.hwndItem == child
                and backend._user32.IsChild(wintypes.HWND(hwnd), target)
                and backend._user32.IsChild(target, wintypes.HWND(child))
                and backend.window_process_id(hwnd) == backend.window_process_id(parent)
                == backend.window_process_id(child) != 0
                and 0 < backend._send_message(target, 0x146, 0, 0)):
            continue
        merged[combo.control_id] = SelectionCombo(**vars(combo), embedded=replace(edit, text=""))
        covered.add(edit.control_id)
    return [merged.get(n.control_id, n) for n in nodes if n.control_id not in covered]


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
    nodes = _selections(backend, hwnd, nodes)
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
