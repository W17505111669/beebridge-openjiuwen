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
    _bbox_iou, control_kind, is_input_candidate,
)
from .desktop_fields import normalized, protected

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
    return label is not None and normalized(label) in {"下一页", "上一页", "next", "previous", "nextpage", "previouspage"}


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


@dataclass(kw_only=True)
class _ToolbarButton(DesktopControlNode):
    toolbar_hwnd: str
    edit_hwnds: tuple[str, ...]


def reconcile_toolbar(native, uia, peers):
    """Deduplicate mirrored Win32 edits before a surrounding Static can win by overlap."""
    unbound = [n for n in uia if n.evidence_role == "unverified"]
    if (len(unbound) != 3 or {n.control_id for n in unbound} != peers.keys()
            or len({bar for bar, _ in peers.values()}) != 1):
        return uia
    buttons = [n for n in unbound if n.class_name == "UIA:Button"]
    edits = [n for n in native if is_input_candidate(n)]
    handles = sorted(child for _, child in peers.values() if child)
    if (len(buttons) != 1 or len(handles) != 2 or handles != sorted(n.control_id for n in edits)
            or len({n.control_id for n in native}) != len(native)):
        return uia
    button, = buttons
    bar_id, _ = peers[button.control_id]
    bar = next(n for n in native if n.control_id == bar_id)
    x, y, w, h = bar.screen_bbox
    bx, by, bw, bh = button.screen_bbox
    if (not bar.enabled or not bar.visible or not x <= bx <= x+w-bw or not y <= by <= y+h-bh
            or any(n.parent_id == button.parent_id and n.control_id not in peers for n in uia)
            or any(n is not button and _bbox_iou(button.rel_bbox, n.rel_bbox) > .75 for n in (*native, *uia))
            or any(bx < ex+ew and ex < bx+bw and by < ey+eh and ey < by+bh
                   for ex, ey, ew, eh in (n.screen_bbox for n in edits))):
        return uia
    # Keep the unbound button read-only and unverified outside the specific fill-only plan.
    snapshot = _ToolbarButton(**vars(button), toolbar_hwnd=bar_id, edit_hwnds=tuple(handles))
    return [n for n in uia if n.control_id not in peers] + [snapshot]


def _toolbar_search(user, hwnd, groups, controls, params):
    """Prove all editors belong to a top-level toolbar and only its search box is targeted."""
    if len(params) != 1 or any(n.class_name.lower() == "uia:tabitem" for n in controls):
        return False
    key, value = next(iter(params.items()))
    key = key.casefold()
    if (key not in {"查找", "搜索", "find", "search"} or not isinstance(value, str)
            or not value or len(value) > 128 or not value.isprintable()):
        return False
    bars = [h for h, cls in groups.get(hwnd, ()) if cls == "rebarwindow32"]
    toolbars = {str(h) for bar in bars for h, cls in groups.get(bar, ()) if cls == "toolbarwindow32"}
    live = {str(h): (str(parent), cls) for parent, children in groups.items()
            for h, cls in children if control_kind(cls) in _DESKTOP_INPUT_CLASSES}
    editors = [n for n in controls if is_input_candidate(n)]
    if (len(editors) != len(live) or {n.control_id for n in editors} != live.keys()
            or len({n.parent_id for n in editors}) != 1):
        return False
    labels = []
    for n in editors:
        if (n.parent_id not in toolbars or n.class_name.lower() != "edit"
                or live[n.control_id] != (n.parent_id, "edit") or protected(n)
                or n.win_style & 0x20 or n.evidence_role
                or not user.IsWindowVisible(wt.HWND(int(n.control_id)))):
            return False
        labels.append((_native_field_label(n, controls) or "").casefold())
    if labels.count(key) != 1 or not set(labels) <= {key, "页码", "page", "page number"}:
        return False
    unknown = [n for n in controls if n.evidence_role == "unverified"]
    if len(unknown) != 1 or not isinstance(unknown[0], _ToolbarButton):
        return False
    button, = unknown
    if (not button.read_only or button.text.casefold() not in {"打开", "open"}
            or button.toolbar_hwnd != editors[0].parent_id or button.edit_hwnds != tuple(sorted(live))
            or any(n.text != "0" for n, label in zip(editors, labels, strict=False) if label != key)):
        return False
    button.evidence_role = "passive_toolbar_button"
    return True


def _tree(user, hwnd, *, toolbar_request=None):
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
            roots.append((h, cls.value.lower()))
    if not roots:
        return None
    if len(roots) != 1:
        raise ValueError("存在多个标签控件，无法确定表单范围")
    root, root_class = roots[0]
    panels = groups.get(root, [])
    # A hidden, childless strip can be a placeholder before the first document opens.
    # A failed count read, a lazy page, or even a hidden panel must still block.
    if (not panels and toolbar_request is not None and root_class == "systabcontrol32"
            and not user.IsWindowVisible(wt.HWND(root)) and _send(user, root, 0x1304) == 0
            and _toolbar_search(user, hwnd, groups, *toolbar_request)):
        return None
    visible = [h for h, _ in panels if user.IsWindowVisible(wt.HWND(h))]
    if len(visible) != 1:
        raise ValueError("无法确定当前标签页")
    return root, visible[0], groups


def passive_tab_headers(backend, hwnd, controls, *, navigation_from="") -> set[str]:
    """Recognize read-only UIA mirrors of a verified native tab strip.

    A tab caption may have no AutomationId. It stays in the frozen observation
    and never becomes an editable field or a clickable target.
    """
    headers = [n for n in controls if n.class_name == "UIA:TabItem"]
    roots = [n for n in controls if _is_tab(n.class_name)]
    if not headers or len(roots) != 1:
        return set()
    root = roots[0]
    if not root.native_id or not root.visible or not root.enabled:
        return set()
    unknown = [n for n in headers if n.evidence_role == "unverified"]
    if not unknown:
        return set()
    try:
        observed = read_pages(backend, hwnd)
    except (ValueError, OSError):
        return set()
    if not observed:
        return set()
    page, pages, count = observed
    names = {n.text for n in headers}
    if (page not in pages or not count == len(headers) == len(names)
            or not all(name.strip() for name in names) or not names.issuperset(pages)):
        return set()
    # A native page may be created on its first visit. Its header is passive
    # only while moving from the observed page. Saving still requires every page.
    if count != len(pages) and (not navigation_from or navigation_from != page):
        return set()
    x, y, w, h = root.screen_bbox
    boxes = []
    for n in headers:
        left, top, width, height = n.screen_bbox
        if (not n.visible or not n.enabled or n.parent_id != "uia:" + root.native_id
                or width <= 0 or height <= 0 or left < x or top < y
                or left + width > x + w or top + height > y + h):
            return set()
        if any(left < right and top < bottom and left + width > left_px and top + height > t
               for left_px, t, right, bottom in boxes):
            return set()
        boxes.append((left, top, left + width, top + height))
    return {n.control_id for n in unknown if not n.native_id and n.read_only
            and n.control_id.startswith("uia:unbound:")}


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


def read_pages(backend, hwnd, *, toolbar_request=None):
    """One read-only source of truth for a plan and its subsequent handoff."""
    user = getattr(backend, "_user32", None)
    tree = (_tree(user, hwnd, toolbar_request=toolbar_request)
            if user is not None and sys.platform == "win32" else None)
    if not tree:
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
    return page, pages, count


def plan(hwnd, backend, controls, params, goal) -> TabPlan | None:
    """Read real control state. Never select a tab to materialize missing content."""
    advertised = any(_is_tab(c.class_name) for c in controls)
    try:
        search = (controls, params) if goal == "" and params and not advertised else None
        observed = read_pages(backend, hwnd, toolbar_request=search)
        if observed is None:
            if advertised:
                raise ValueError("标签页控件不可用")
            return None
        page, pages, count = observed
        return _plan(pages, page, count, params, goal)
    except (ValueError, OSError) as exc:
        return TabPlan(blocked=[f"无法核验标签页，请分步核对后重试（{exc}）。"])
