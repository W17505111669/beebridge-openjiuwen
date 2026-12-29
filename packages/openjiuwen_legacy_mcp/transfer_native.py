"""Reviewed HWND layouts for two named teaching programs only. No input emulation."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
from hashlib import sha256
import json
from pathlib import Path

import psutil
import win32con as wc
import win32gui as gui
import win32process

from .transfer_lab import KEYS, SOURCE_LABELS, field, history, record, require, ticket

SOURCE = "出库查询 A · 隔离练习"
MAIN = "发运工作台 B · 隔离练习"
CHILD = "承运登记 B · 隔离练习"

_send = ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW
_send.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)]
_send.restype = ctypes.c_ssize_t
_find = ctypes.WinDLL("user32", use_last_error=True).FindWindowExW
_find.argtypes = [wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR]
_find.restype = wt.HWND
_user = ctypes.WinDLL("user32", use_last_error=True)
_window_dpi = _user.GetWindowDpiAwarenessContext
_window_dpi.argtypes = [wt.HWND]
_window_dpi.restype = wt.HANDLE
_thread_dpi = _user.SetThreadDpiAwarenessContext
_thread_dpi.argtypes = [wt.HANDLE]
_thread_dpi.restype = wt.HANDLE


def _message(hwnd, message, size=0, buffer=None):
    count = ctypes.c_size_t()
    require(_send(hwnd, message, size, ctypes.addressof(buffer) if buffer is not None else 0,
                  wc.SMTO_ABORTIFHUNG, 1200, ctypes.byref(count)))
    return count.value


def _text(hwnd, *, ledger=False):
    length = _message(hwnd, wc.WM_GETTEXTLENGTH)
    require(length <= (2_000_000 if ledger else 256))
    buffer = ctypes.create_unicode_buffer(length + 2)
    count = _message(hwnd, wc.WM_GETTEXT, len(buffer), buffer)
    require(length == count == len(buffer.value))
    return buffer.value


def _source_layout():
    layout = {
        200: ("Static", "出库练习账套 · 第一行是当前单据", 16, 12, 360, 32),
        201: ("Static", "修订", 412, 12, 54, 32),
        202: ("Static", None, 470, 12, 130, 32),
        401: ("Button", "下一单", 618, 12, 136, 32),
    }
    for i, label in enumerate(SOURCE_LABELS):
        x = 16 + 150 * i
        layout[210 + i] = ("Static", label, x, 56, 136, 32)
        for n in range(10):
            layout[100 + 5*n + i] = ("Static", None, x, 92 + 37*n, 136, 32)
    return layout


def _target_layout(child):
    layout = {
        200: ("Static", "发运练习账套", 20, 14, 128, 34),
        300: ("Static", None, 154, 14, 522, 34),
    }
    labels = ("发运单号", "收货人", "收货地", "承运商", "运单号")
    for i in range(3 if child else 0, 5):
        y = 60 + 46 * (i-3 if child else i)
        layout[201+i] = ("Static", labels[i], 20, y, 128, 34)
        layout[101+i] = ("Edit", None, 154, y, 522, 34)
    if child:
        layout[404] = ("Button", "应用承运商", 340, 168, 156, 34)
        layout[405] = ("Button", "取消登记", 520, 168, 156, 34)
    else:
        layout[401] = ("Button", "登记承运商", 154, 300, 156, 34)
        layout[402] = ("Button", "保存发运单", 340, 300, 156, 34)
        layout[403] = ("Button", "放弃草稿", 520, 300, 156, 34)
        layout[206] = ("Static", "已保存 · 票号 / 发运单号 / 收货人 / 收货地 / 承运商 / 运单号", 20, 344, 656, 34)
        layout[301] = ("Edit", None, 20, 384, 656, 162)
    return layout


_LAYOUTS = {
    SOURCE: ((774, 480), _source_layout()),
    MAIN: ((700, 566), _target_layout(False)),
    CHILD: ((700, 228), _target_layout(True)),
}


def _pid(hwnd):
    return win32process.GetWindowThreadProcessId(hwnd)[1]


def _require_new(snapshot, number):
    require(not any(item["values"]["shipment_no"].casefold() == number.casefold() for item in snapshot["history"]))


def _controls(hwnd, title, pid):
    # Compare in the source window's own logical units. In particular, the
    # console may be per-monitor aware while a legacy WinForms program is not.
    context = _window_dpi(hwnd)
    require(context and _pid(hwnd)==pid)
    prior = _thread_dpi(context)
    require(prior)
    try:
        return _checked_controls(hwnd,title,pid)
    finally:
        require(_thread_dpi(prior))


def _checked_controls(hwnd, title, pid):
    (w, h), layout = _LAYOUTS[title]
    require(gui.GetClientRect(hwnd) == (0, 0, w, h))
    handles = []
    gui.EnumChildWindows(hwnd, lambda handle, _: handles.append(handle) or True, None)
    by_id = {gui.GetDlgCtrlID(handle): handle for handle in handles}
    require(len(handles) == len(layout) and by_id.keys() == layout.keys())
    left, top = gui.ClientToScreen(hwnd, (0, 0))
    for cid, handle in by_id.items():
        kind, caption, x, y, width, height = layout[cid]
        require(gui.GetParent(handle) == hwnd and _pid(handle) == pid and gui.GetClassName(handle) == kind
                and gui.IsWindowVisible(handle) and gui.IsWindowEnabled(handle)
                and gui.GetWindowRect(handle) == (left+x, top+y, left+x+width, top+y+height))
        style = gui.GetWindowLong(handle, wc.GWL_STYLE)
        if kind == "Edit":
            require(not style & wc.ES_PASSWORD and bool(style & wc.ES_MULTILINE) == (cid == 301)
                    and bool(style & wc.ES_READONLY) == (title == MAIN and cid in (104, 105, 301)))
        elif kind == "Button":
            require(style & 15 == wc.BS_PUSHBUTTON)
        if caption is not None:
            require(_text(handle) == caption)
    return by_id


class Window:
    """Pin the first known parent, its process start, image, trust rule and every control handle."""

    def __init__(self, runtime, exe, pid, created, digest, root):
        self.runtime, self.exe, self.pid, self.created, self.digest = runtime, exe, pid, created, digest
        self.title = {"TransferSource.exe": SOURCE, "TransferDesk.exe": MAIN}[exe.name]
        self.root = root
        self.instance = sha256(f"{digest}/{pid}/{created}/{root}".encode()).hexdigest()
        self._child = self._parent = None
        self._ticket = self._history = None
        self._family()

    def _identity(self):
        process = psutil.Process(self.pid)
        rule = self.runtime / "desktop_fill_trust" / (self.digest + ".json")
        require(process.create_time() == self.created and Path(process.exe()) == self.exe
                and self.exe.resolve(strict=True) == self.exe and sha256(self.exe.read_bytes()).hexdigest() == self.digest
                and rule.resolve(strict=True) == rule and rule.stat().st_nlink == 1
                and json.loads(rule.read_text("utf8")) == dict(executable=str(self.exe), adapter="restricted-transfer-only"))

    def _family(self):
        self._identity()
        handles = []
        gui.EnumWindows(lambda hwnd, _: handles.append(hwnd) or True, None)
        family = {}
        titles = {SOURCE} if self.title == SOURCE else {MAIN, CHILD}
        # See demonstration_native. Some Windows builds attach this exact
        # pair of non-activating, titleless input indicators to the GUI PID.
        styles = {"UAC_InputIndicatorOverlayWnd": 0x08200008, "UAC Input Indicator": 0x08080028}
        indicators = set()
        for hwnd in handles:
            if not gui.IsWindowVisible(hwnd) or _pid(hwnd) != self.pid:
                continue
            title = gui.GetWindowText(hwnd)
            name = gui.GetClassName(hwnd)
            if name in styles:
                require(not title and not gui.GetWindow(hwnd, wc.GW_OWNER) and gui.IsWindowEnabled(hwnd)
                        and name not in indicators and gui.GetWindowLong(hwnd, wc.GWL_EXSTYLE) == styles[name])
                indicators.add(name)
                continue
            require(title in titles and title not in family and not gui.IsIconic(hwnd)
                    and name.startswith("WindowsForms10.Window."))
            family[title] = hwnd
        require(not indicators or indicators == styles.keys())
        for title in titles:
            found = _find(None, None, None, title)
            require(found == family.get(title) and (not found or not _find(None, found, None, title)))
        require(family.get(self.title) == self.root and not gui.GetWindow(self.root, wc.GW_OWNER))
        child = family.get(CHILD)
        require(bool(gui.IsWindowEnabled(self.root)) == (child is None))
        parent = _controls(self.root, self.title, self.pid)
        if self.title == MAIN:
            current = ticket(_text(parent[300]))
            rows = history(_text(parent[301], ledger=True))
            if self._parent is not None and current != self._ticket:
                # This exercise has a new document view per ticket. Only
                # accept its replacement after an independently visible save.
                ids = {101,102,103,104,105,401,402,403}
                require(not child and all(not gui.IsWindow(self._parent[k]) for k in ids)
                        and all(parent[k]==h for k,h in self._parent.items() if k not in ids)
                        and len(rows)==len(self._history)+1 and rows[:-1]==self._history
                        and rows[-1]["ticket"]==self._ticket
                        and all(not _text(parent[i]) for i in range(101,106)))
            else:
                require(self._parent is None or self._parent == parent)
            require(current==_text(parent[300]))
            self._ticket,self._history=current,rows
        else:
            require(self._parent is None or self._parent == parent)
        self._parent = parent
        if child:
            require(gui.GetWindow(child, wc.GW_OWNER) == self.root and gui.IsWindowEnabled(child))
            detail = _controls(child, CHILD, self.pid)
            require(self._child is None or self._child == (child, detail))
            self._child = (child, detail)
            return parent, detail
        self._child = None
        return parent, None

    def source(self):
        parent, _ = self._family()
        revision = _text(parent[202])
        rows = [record(_text(parent[100+5*r+i]) for i in range(5)) for r in range(10)]
        require(str(int(revision)) == revision and int(revision) >= 0 and revision == _text(parent[202])
                and len({row["shipment_no"] for row in rows}) == 10)
        return dict(account="出库练习账套", instance=self.instance, revision=revision, rows=rows)

    def _observe(self):
        parent, child = self._family()
        number = ticket(_text(parent[300]))
        ledger = history(_text(parent[301], ledger=True))
        require(not any(item["ticket"] == number for item in ledger))
        values = {}
        if child:
            require(number == _text(child[300]) and not _text(parent[104]) and not _text(parent[105]))
        for i, key in enumerate(KEYS):
            panel = child if child and i >= 3 else parent
            value = _text(panel[101+i])
            values[key] = field(key, value) if value else ""
        require(number == _text(parent[300]))
        return dict(instance=self.instance, title=MAIN, page="child" if child else "main", ticket=number,
                    values=values, history=ledger), child or parent

    def observe(self):
        snapshot = self._observe()
        require(snapshot == self._observe())
        return snapshot

    def _send_once(self, snapshot, cid, expected, value=None):
        before, handles = snapshot
        require(expected is None or before == expected)
        hwnd = handles[cid]
        window = self.root if before["page"] == "main" else self._child[0]
        require(_pid(hwnd) == self.pid and gui.GetParent(hwnd) == window and gui.GetDlgCtrlID(hwnd) == cid
                and gui.IsWindowEnabled(window) and gui.IsWindowEnabled(hwnd) and gui.IsWindowVisible(hwnd))
        if value is None:
            _message(hwnd, wc.BM_CLICK)
            if cid == 402:
                # Only the actual synchronous send can provide this witness.
                # A matching later register entry alone may be a manual save.
                self.dispatched_ticket = before["ticket"]
        else:
            require(_message(hwnd, wc.WM_SETTEXT, buffer=ctypes.create_unicode_buffer(value)))

    def edit(self, key, value, expected=None):
        field(key, value)
        snapshot = self.observe()
        before = snapshot[0]
        require((key in KEYS[:3]) == (before["page"] == "main") and not before["values"][key])
        _require_new(before, value if key == "shipment_no" else before["values"]["shipment_no"])
        self._send_once(snapshot, 101+KEYS.index(key), expected, value)
        before["values"][key] = value
        require(before == self.observe()[0])

    def click(self, action, expected=None):
        snapshot = self.observe()
        before = snapshot[0]
        values = before["values"]
        require((action == "ship_apply") == (before["page"] == "child"))
        require(all(values[key] for key in KEYS[:3]))
        _require_new(before, values["shipment_no"])
        if action == "ship_open":
            require(not values["carrier"] and not values["tracking_no"])
        else:
            require(all(values.values()))
        self._send_once(snapshot, {"ship_open": 401, "ship_apply": 404, "ship_save": 402}[action], expected)
        after = self.observe()[0]
        if action == "ship_save":
            require(before["ticket"] != after["ticket"])
            before["history"].append(dict(ticket=before["ticket"], values=values))
            before.update(ticket=after["ticket"], values=dict.fromkeys(KEYS, ""))
        before["page"] = "child" if action == "ship_open" else "main"
        require(after == before)
