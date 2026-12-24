"""Read a native tab tree without switching pages or interacting with its editors."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes as wt
from dataclasses import dataclass, field
from typing import Any

from . import desktop_money as money
from .intent import digest
from .desktop_adapter import (
    DesktopControlNode, _DESKTOP_EDIT_CLASSES, _DESKTOP_INPUT_CLASSES, _native_field_label,
)
from .desktop_fields import normalized

_LABELS = {"static", "label", "tlabel"}
_CONTROL_TYPES = _LABELS | _DESKTOP_INPUT_CLASSES


@dataclass
class TabPlan:
    page: str = ""
    business_id: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    policy_values: dict[str, str] = field(default_factory=dict)
    blocked: list[str] = field(default_factory=list)
    fields_digest: str = ""


def _risk_field(key):
    _, _, label = money._field(key)
    return money._FREQUENCY.search(label) or (
        not money._NON_MONEY.search(label)
        and any(pattern.search(label) for pattern in (money._AMOUNT, money._PAYMENT, money._SUMMARY, money._UNIT))
    ) or money._QTY.search(label)


def navigation(label):
    return normalized(label) in {"下一页", "上一页", "next", "previous", "nextpage", "previouspage"}


def _plan(pages, page, count, params, goal):
    """Only a single visible page may be written per verified step."""
    from .desktop_outcome import business_id

    result = TabPlan(page=page)
    navigate = navigation(goal)
    complete = count == len(pages)
    if not complete and not navigate:
        result.blocked.append("尚有标签页未加载，无法核验整单金额。请分步打开各页并核对后保存。")

    by_name = {normalized(key): key for key in pages[page]}
    other_names = {normalized(key) for name, values in pages.items() if name != page for key in values}
    resolved = {}
    unscoped = []
    for key, value in params.items():
        scope, sep, label = key.partition("::")
        name = normalized(label if sep else key)
        if (sep and scope.strip() != page) or name not in by_name or by_name[name] in resolved:
            result.blocked.append(f"当前页为“{page}”，请分步填写各页，并使用“页名::字段名”区分同名项（{key}）。")
            break
        if not sep:
            unscoped.append(name)
        resolved[by_name[name]] = value

    # A second field unique to this page can supply the missing context.
    anchored = any(normalized(key) not in other_names for key in resolved)
    if unscoped and (not anchored or (len(resolved) == 1 and not complete)):
        suggestion = f"{page}::{by_name[unscoped[0]]}"
        result.blocked.append(f"无法确定同名字段的所属页，请使用“{suggestion}”或分步指定本页特有字段。")
    if not result.blocked:
        result.params = resolved

    # Compare the observed form after applying only the explicitly planned edits.
    # Hidden pages and every non-target field must remain identical through save.
    result.fields_digest = digest({**pages, page: {**pages[page], **result.params}})
    numbers = set()
    for name, values in pages.items():
        number = business_id({**values, **result.params} if name == page else values)
        if number:
            numbers.add(number)
        for key, previous in values.items():
            supplied = name == page and key in result.params
            if not navigate and not supplied and _risk_field(key):
                result.policy_values[f"{name}::{key}"] = previous
    if len(numbers) == 1:
        result.business_id = numbers.pop()
    return result


def _send(user, hwnd, message, size=0, address=0):
    result = ctypes.c_size_t()
    if not user.SendMessageTimeoutW(wt.HWND(hwnd), message, wt.WPARAM(size), wt.LPARAM(address),
                                    0x0002 | 0x0020, 500, ctypes.byref(result)):
        raise OSError("无法在超时前读取标签控件")
    return result.value


def _text(user, hwnd):
    # GetWindowText does not return other processes' edit text.
    length = _send(user, hwnd, 0x000E)
    if length > 65535:
        raise ValueError("字段内容过长")
    buf = ctypes.create_unicode_buffer(length + 2)
    if _send(user, hwnd, 0x000D, len(buf), ctypes.addressof(buf)) != length:
        raise ValueError("读取时字段发生变化")
    return buf.value.strip()


def _is_tab(cls):
    return "systabcontrol32" in cls.lower().split(".")


def _tree(user, hwnd):
    children = []
    callback = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    @callback
    def add(h, _):
        children.append(h)
        return True

    user.EnumChildWindows(wt.HWND(hwnd), add, 0)
    user.GetParent.restype = wt.HWND
    roots, groups = [], {}
    owner = wt.DWORD()
    if not user.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(owner)):
        raise OSError("窗口已更换")
    for h in children:
        child_pid = wt.DWORD()
        user.GetWindowThreadProcessId(wt.HWND(h), ctypes.byref(child_pid))
        if child_pid.value != owner.value:
            raise OSError("窗口层次发生变化")
        cls = ctypes.create_unicode_buffer(256)
        if not user.GetClassNameW(wt.HWND(h), cls, len(cls)):
            raise OSError("无法核验控件类型")
        groups.setdefault(user.GetParent(wt.HWND(h)), []).append((h, cls.value.lower()))
        if _is_tab(cls.value):
            roots.append(h)
    if not roots:
        return None
    if len(roots) != 1:
        raise ValueError("存在多个标签控件，无法确定表单范围")
    root = roots[0]
    panels = groups.get(root, [])
    visible = [h for h, _ in panels if user.IsWindowVisible(wt.HWND(h))]
    if len(visible) != 1:
        raise ValueError("无法确定当前标签页")
    return root, visible[0], groups


def current_page(hwnd: int) -> str:
    """Return an empty name when a transition cannot be verified."""
    if sys.platform != "win32":
        return ""
    try:
        user = ctypes.WinDLL("user32")
        tree = _tree(user, hwnd)
        return _text(user, tree[1]) if tree else ""
    except (OSError, ValueError):
        return ""


def _read_page(backend, panel, groups):
    user = backend._user32
    values = {}
    pending = [panel]
    while pending:
        parent = pending.pop()
        px, py, pw, ph = backend._window_rect(parent)
        siblings = []
        for h, cls in groups.get(parent, []):
            kind = next((c for c in cls.split(".") if c in _CONTROL_TYPES), "")
            if not kind:
                pending.append(h)
                continue
            if kind in _DESKTOP_EDIT_CLASSES and user.GetWindowLongW(wt.HWND(h), -16) & 0x20:  # ES_PASSWORD
                raise ValueError("无法核验受保护字段")
            x, y, w, height = backend._window_rect(h)
            box = ((x - px) / pw, (y - py) / ph, w / pw, height / ph)
            siblings.append(DesktopControlNode(str(h), kind, _text(user, h), box))
        paired = set()
        for node in siblings:
            if node.class_name in _DESKTOP_INPUT_CLASSES:
                label = _native_field_label(node, siblings)
                if not label or any(normalized(k) == normalized(label) for k in values):
                    raise ValueError("标签页字段无明确名称或存在同页重名")
                paired.add(normalized(label))
                values[label] = node.text
        for node in siblings:
            if node.class_name in _LABELS and _risk_field(node.text) and normalized(node.text) not in paired:
                raise ValueError("风险字段缺少可核验的输入控件")
    if not values:
        raise ValueError("标签页尚无可核验字段")
    return values


def plan(hwnd, backend, controls, params, goal) -> TabPlan | None:
    """Read real control state. Never select a tab to materialize missing content."""
    advertised = any(_is_tab(c.class_name) for c in controls)
    try:
        user = getattr(backend, "_user32", None)
        tree = _tree(user, hwnd) if user is not None and sys.platform == "win32" else None
        if not tree:
            if advertised:
                raise ValueError("标签页控件不可用")
            return None
        root, selected, groups = tree
        count = _send(user, root, 0x1304)  # TCM_GETITEMCOUNT
        if not len(groups[root]) <= count <= 256:
            raise ValueError("标签页数量异常")
        pages = {}
        for panel, _ in groups[root]:
            name = _text(user, panel)
            if not name or name in pages:
                raise ValueError("标签页名称为空或重复")
            pages[name] = _read_page(backend, panel, groups)
        page = _text(user, selected)
        if page not in pages or not user.IsWindowVisible(wt.HWND(selected)):
            raise ValueError("读取期间发生翻页")
        return _plan(pages, page, count, params, goal)
    except (ValueError, OSError) as exc:
        return TabPlan(blocked=[f"无法核验标签页，请分步核对后重试（{exc}）。"])
