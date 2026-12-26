"""Read-only source of scoped FormLab Pro shipping evidence."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
from dataclasses import dataclass
from hashlib import blake2b
from pathlib import Path
import re
from secrets import token_bytes
from threading import Event, Thread
from time import monotonic

import psutil

from . import desktop_outcome, desktop_transition
from .desktop_adapter import DesktopControlNode, Win32DesktopBackend, _native_field_label


class DemoError(ValueError):
    """Only closed codes cross the recorder boundary."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, repr=False)
class Practice:
    """Supplied by the trusted local practice launcher. Never from an HTTP body."""

    target: str
    pattern: str
    pid: int
    created: float
    executable: str


def _require(condition, code="unsafe"):
    if not condition:
        raise DemoError(code)


def _family(windows, root, pattern):
    """Exactly the selected form, optionally with its one reviewed child."""
    expected = root.title.replace("发运单 ", "承运登记 ", 1)
    _require(root.enabled and not root.owner and expected != root.title and root in windows
             and re.search(pattern, root.title) and re.search(pattern, expected), "target")
    if len(windows) == 1:
        return None
    _require(len(windows) == 2)
    other = next((w for w in windows if w.hwnd != root.hwnd), None)
    _require(other and other.pid == root.pid and other.owner == root.hwnd
             and other.enabled and other.title == expected)
    return other


def _mask_panel(nodes, child, read, salt):
    """Verify the *whole* native vocabulary before requesting any input text.

    Keep only temporary keyed comparisons to prove exact cross-window return,
    including leading zeroes. Neither these comparisons nor values leave here
    as part of a draft, status message or exception.
    """
    labels = desktop_transition._FIELDS["carrier" if child else "shipment"]
    expected = {"950": ("Static", None), "903": ("Button", "验收记录")}
    if child:
        expected.update({"900": ("Button", "应用承运商"), "901": ("Button", "取消登记")})
    else:
        expected.update({"900": ("Button", "保存发运单"), "901": ("Button", "登记承运商"),
                         "902": ("Button", "打开并行单")})
    for i, label in enumerate(labels):
        expected[str(1000+i)] = ("Edit", label)
        expected[str(30000+2*i)] = ("Static", label)
    _require(len(nodes) == len(expected) == len({n.control_id for n in nodes})
             and {n.native_id for n in nodes} == expected.keys()
             and len({n.parent_id for n in nodes}) == 1)
    for n in nodes:
        kind, label = expected[n.native_id]
        _require(n.enabled and n.visible and n.class_name == kind)
        if kind == "Edit":
            _require(not n.win_style & 0x20 and n.read_only == (not child and int(n.native_id) >= 1003))
        else:
            _require(kind != "Button" or n.win_style & 15 == 11)
            n.text = read(n)
            if n.native_id == "950":
                _require(n.text == "等待录入" or (not child and n.text == "承运信息已带回，等待保存"))
            else:
                _require(n.text == label)
    edits = [n for n in nodes if n.class_name == "Edit"]
    for n in edits:
        _require(_native_field_label(n, nodes) == expected[n.native_id][1])
    for n in edits:
        value = read(n)
        if value:
            _require(0 < len(value) <= 256 and value.isprintable())
            n.text = blake2b(value.encode("utf-8"), key=salt, digest_size=24).hexdigest()


def _enum(user, parent=None):
    handles = []
    callback = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)(lambda h, _: handles.append(h) is None)
    if parent is None:
        _require(user.EnumWindows(callback, 0), "target")
    else:
        user.EnumChildWindows(wt.HWND(parent), callback, 0)
    return handles


class _Reader(Win32DesktopBackend):
    """Narrower than discovery: no generic control text pass or fallback."""

    _indicators = None

    def __init__(self, pid):
        super().__init__()
        self.pid = pid
        self.salt = token_bytes(32)
        self.edits = {}
        self.buttons = {}
        self._user32.SendMessageTimeoutW.argtypes = [
            wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)
        ]
        self._user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    def windows(self):
        windows = []
        # Windows can attach this pair of WS_EX_NOACTIVATE input indicators
        # to the target PID. Pin the exact pair, never exempt titleless popups.
        styles = {"UAC_InputIndicatorOverlayWnd": 0x08200008, "UAC Input Indicator": 0x08080028}
        indicators = {}
        for hwnd in _enum(self._user32):
            if self.window_process_id(hwnd) != self.pid:
                continue
            entry = desktop_outcome._window(hwnd, self)
            if entry:
                _require(not self._user32.IsIconic(hwnd) and entry.pid == self.pid)
                name = self._get_class_name(hwnd)
                if name in styles:
                    _require(not entry.title and not entry.owner and entry.enabled and name not in indicators
                             and self._user32.GetWindowLongW(hwnd, -20) == styles[name])
                    indicators[name] = hwnd
                    continue
                _require(name.startswith("WindowsForms10.Window."))
                windows.append(entry)
        _require(not indicators or indicators.keys() == styles.keys())
        _require(self._indicators is None or self._indicators == indicators)
        self._indicators = indicators
        return windows

    def _read(self, node):
        hwnd = wt.HWND(int(node.control_id))
        user = self._user32
        _require(self.window_process_id(hwnd.value) == self.pid
                 and user.GetParent(hwnd) == int(node.parent_id)
                 and user.GetDlgCtrlID(hwnd) == int(node.native_id)
                 and user.GetWindowLongW(hwnd, -16) == node.win_style
                 and self._get_class_name(hwnd.value) == node.class_name)
        text = ctypes.create_unicode_buffer(258)
        count = ctypes.c_size_t()
        # WM_GETTEXT; abandon hung or disappearing windows, never truncate.
        ok = user.SendMessageTimeoutW(hwnd, 0x000D, len(text), ctypes.addressof(text),
                                      0x22, 100, ctypes.byref(count))
        _require(ok and count.value < len(text)-1, "target")
        return text.value

    def inspect_controls(self, hwnd):
        user = self._user32
        children = _enum(user, hwnd)
        containers = [h for h in children if user.GetParent(h) == hwnd]
        _require(len(containers) == 1)
        parent = containers[0]
        _require(self.window_process_id(parent) == self.pid and self.window_usable(parent)
                 and self._get_class_name(parent).startswith("WindowsForms10.Window."))
        x, y, w, h = self._window_rect(hwnd)
        nodes = []
        for handle in children:
            if handle == parent:
                continue
            _require(self.window_process_id(handle) == self.pid and self.window_usable(handle)
                     and user.GetParent(handle) == parent)
            left, top, width, height = rect = self._window_rect(handle)
            _require(width > 4 and height > 4)
            nodes.append(DesktopControlNode(
                str(handle), self._get_class_name(handle), "",
                ((left-x)/w, (top-y)/h, width/w, height/h), rect,
                parent_id=str(parent), native_id=str(user.GetDlgCtrlID(handle)),
                win_style=user.GetWindowLongW(handle, -16)
            ))
        _mask_panel(nodes, hwnd != self.root, self._read, self.salt)
        self.edits[hwnd] = {int(n.control_id): _native_field_label(n, nodes)
                            for n in nodes if n.class_name == "Edit"}
        self.buttons[hwnd] = {int(n.control_id): n.native_id for n in nodes if n.class_name == "Button"}
        return nodes


_FOREGROUND, _SHOW, _VALUE, _INVOKED = 3, 0x8002, 0x800E, 0x8013


class Native:
    """Collect bounded WinEvent hints for a single launcher-pinned PID.

    The foreground check is independent of WinEvent delivery. An unrelated
    application never supplies event data, captions, controls or screenshots.
    """

    def __init__(self, practice):
        self._practice = practice
        self._identity()
        self._reader = _Reader(practice.pid)
        self._user = self._reader._user32
        windows = self._reader.windows()
        _require(len(windows) == 1, "target")
        self._root = windows[0]
        self._reader.root = self._root.hwnd
        _family(windows, self._root, practice.pattern)
        self.initial = desktop_transition.observe(self._reader, self._root.hwnd, "open")
        _require(self.initial.ready() and windows == self._reader.windows(), "target")
        self._child = None
        self._pending = []
        self._closed = Event()
        self._started = Event()
        self._failure = False
        self._active = False
        self._cache = None
        self._refresh = 0

    def _identity(self):
        p = self._practice
        _require(type(p.pid) is int and p.pid > 0 and p.pattern and p.executable, "target")
        process = psutil.Process(p.pid)
        _require(process.create_time() == p.created and Path(process.exe()).resolve(strict=True)
                 == Path(p.executable).resolve(strict=True), "target")
        # desktop_transition.observe separately verifies the reviewed binary digest.

    def _foreground(self):
        return self._user.GetForegroundWindow()

    def _callback(self, hook, event, hwnd, obj, child, tid, event_time):
        if not hwnd or self._closed.is_set():
            return
        if event == _SHOW and (obj != 0 or self._user.GetWindowLongW(hwnd, -16) & 0x40000000):
            return  # OBJID_WINDOW, excluding WS_CHILD
        if len(self._pending) >= 128:
            self._failure = True
        else:
            self._pending.append((event, hwnd))

    def _pump(self):
        message = wt.MSG()
        for _ in range(128):
            if not self._user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                return
        self._failure = True

    def _run(self, tick):
        hooks = []
        user = self._user
        try:
            callback_type = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG,
                                              wt.DWORD, wt.DWORD)
            callback = callback_type(self._callback)
            user.SetWinEventHook.argtypes = [
                wt.DWORD, wt.DWORD, wt.HANDLE, callback_type, wt.DWORD, wt.DWORD, wt.DWORD
            ]
            user.SetWinEventHook.restype = wt.HANDLE
            user.UnhookWinEvent.argtypes = [wt.HANDLE]
            for kind in (_FOREGROUND, _SHOW, _VALUE, _INVOKED):
                handle = user.SetWinEventHook(kind, kind, None, callback, self._practice.pid, 0, 0)
                _require(handle, "target")
                hooks.append(handle)
            self._started.set()
            while not self._closed.is_set():
                self._pump()
                tick()
                self._closed.wait(.025)
        except Exception:
            self._failure = True
            if self._started.is_set():
                tick()
        finally:
            for hook in hooks:
                user.UnhookWinEvent(hook)
            self._started.set()

    def start(self, tick):
        Thread(target=self._run, args=(tick,), name="shipping-observer", daemon=True).start()
        _require(self._started.wait(2) and not self._failure, "target")

    def close(self):
        self._closed.set()

    def _signals(self, source, dest, target):
        _require(not self._failure, "gap")
        events, self._pending = self._pending, []
        foreground = [h for event,h in events if event==_FOREGROUND]
        _require(not foreground or foreground==[target])
        _require(sum(1 for event,_ in events if event==_INVOKED)<=1)
        controls = self._reader.edits[target]
        changed = {h for event, h in events if event == _VALUE}
        shown = {h for event, h in events if event == _SHOW}
        invoked = {h for event, h in events if event == _INVOKED}
        _require(not shown - {target} and not changed - controls.keys())
        if invoked:
            origin = self._child.hwnd if source == "carrier" else self._root.hwnd
            buttons = self._reader.buttons[origin]
            expected = "900" if source == "carrier" else "901"
            _require(source != dest and all(buttons.get(h) == expected for h in invoked))
        if source == dest:
            _require(not shown, "gap")
            return {controls[h] for h in changed}
        if dest == "carrier":
            # The two initially empty fields can emit several creation events.
            # View.proves still requires *both* to be empty and the owner exact.
            _require(shown == {target}, "gap")
        else:
            _require({controls[h] for h in changed} == {"承运商", "运单号"}, "gap")
        return {dest}

    def _destroyed(self, hwnd):
        # FormLab detaches the owner briefly during destruction. Do not read
        # from that window or act on it while the OS retires the old HWND.
        until=monotonic()+.080
        while self._user.IsWindow(wt.HWND(hwnd)):
            if monotonic()>=until:
                return False
            Event().wait(.005)
        return True

    def _family_snapshot(self, previous_kind, windows):
        if (previous_kind=="carrier" and self._active and self._child and len(windows)==2
                and self._root in windows and self._child not in windows):
            other=next(w for w in windows if w!=self._root)
            old=self._child
            _require((other.hwnd,other.pid,other.title)==(old.hwnd,old.pid,old.title)
                     and other.owner in (0,self._root.hwnd) and self._destroyed(old.hwnd))
            windows=self._reader.windows()
            _require(windows==[self._root],"target")
        child=_family(windows,self._root,self._practice.pattern)
        if previous_kind=="carrier" and self._child and child is None:
            # Hidden is not closed. Check even if enumeration has already
            # dropped the child and the owner is back in the foreground.
            _require(self._destroyed(self._child.hwnd),"target")
        return windows,child

    def sample(self, previous_kind):
        _require(not self._failure, "gap")
        fg = self._foreground()
        if not fg or self._reader.window_process_id(fg) != self._practice.pid:
            self._active = False
            return None
        if self._active and fg == self._last_hwnd and (_FOREGROUND, fg) in self._pending:
            # The same form was activated again between checks. Re-arm explicitly.
            self._active = False
            return None
        if (self._active and fg == self._last_hwnd and not self._pending
                and monotonic() < self._refresh):
            return self._cache, set()
        self._identity()
        windows,child = self._family_snapshot(previous_kind,self._reader.windows())
        if child:
            _require(self._child is None or child == self._child, "target")
        target = child.hwnd if child else self._root.hwnd
        kind = "carrier" if child else "open" if previous_kind == "open" else "shipment"
        pending_before = len(self._pending)
        try:
            _require(fg == target, "target")
            view = desktop_transition.observe(self._reader, target, kind)
            self._pump()
            _require(self._foreground() == fg and windows == self._reader.windows(), "gap")
        except (DemoError, desktop_transition.WindowRefused) as exc:
            # A user transition may fall inside the read. Take one coherent
            # destination sample. Never retry an action or lose event hints.
            if not self._active or (isinstance(exc, DemoError) and exc.code=="unsafe"):
                raise
            self._identity()
            if previous_kind=="open" and not self._child and fg==self._root.hwnd:
                windows=self._reader.windows()
                child=_family(windows,self._root,self._practice.pattern)
                _require(child is not None,"target")
                target,kind=child.hwnd,"carrier"
            elif (previous_kind=="carrier" and self._child and fg==self._child.hwnd
                  and self._destroyed(fg)):
                windows=self._reader.windows()
                _require(windows==[self._root],"target")
                child,target,kind=None,self._root.hwnd,"shipment"
            else:
                raise
            fg=self._foreground()
            _require(fg==target,"target")
            view = desktop_transition.observe(self._reader,target,kind)
        self._pump()
        _require(self._foreground() == fg and windows == self._reader.windows(), "gap")
        # A VALUE event may arrive after this field was read but before the
        # final pump. Re-sample once on that same window, retaining all hints.
        late=self._pending[pending_before:]
        if (self._active and kind==previous_kind and view==self._cache and late
                and all(event==_VALUE for event,_ in late) and len(set(late))==1):
            view=desktop_transition.observe(self._reader,target,kind)
            self._pump()
            _require(self._foreground()==fg and windows==self._reader.windows(),"gap")
        if self._active and fg==self._last_hwnd and (_FOREGROUND,fg) in self._pending:
            self._active=False
            return None
        events = self._signals(previous_kind, kind, target)
        self._active, self._last_hwnd = True, fg
        self._child, self._cache, self._refresh = child, view, monotonic() + .2
        return view, events
