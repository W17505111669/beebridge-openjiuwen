"""Scoped CUA input on the native driver's isolated desktop."""

import asyncio
import ctypes as c
import re
import threading
from ctypes import wintypes as w
from dataclasses import replace

from packages.swarm_agents.runtime import WriteGate

from . import nocode_native as native
from .cua_desktop import CuaRefused, _invoke, _require, _Snapshot, _window


def preflight() -> None:
    """Warm the SDK before authorization without constructing any host backend."""
    try:
        from openjiuwen.harness.tools.cua.desktop_tools import CuaDesktop, build_cua_desktop_tools

        _require(callable(CuaDesktop) and callable(build_cua_desktop_tools))
    except Exception:
        raise CuaRefused("cua_unavailable") from None


class _GuiInfo(c.Structure):
    _fields_ = [("cbSize", w.DWORD), ("flags", w.DWORD), ("hwndActive", w.HWND),
                ("hwndFocus", w.HWND), ("hwndCapture", w.HWND), ("hwndMenuOwner", w.HWND),
                ("hwndMoveSize", w.HWND), ("hwndCaret", w.HWND), ("rcCaret", w.RECT)]


_Visit = getattr(c, "WINFUNCTYPE", c.CFUNCTYPE)(w.BOOL, w.HWND, w.LPARAM)


def _user32():
    api = c.WinDLL("user32")
    api.GetThreadDesktop.argtypes = [w.DWORD]
    api.GetThreadDesktop.restype = w.HANDLE
    api.EnumDesktopWindows.argtypes = [w.HANDLE, _Visit, w.LPARAM]
    api.OpenInputDesktop.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    api.OpenInputDesktop.restype = w.HANDLE
    api.CloseDesktop.argtypes = [w.HANDLE]
    api.GetUserObjectInformationW.argtypes = [w.HANDLE, c.c_int, w.LPVOID, w.DWORD, c.POINTER(w.DWORD)]
    api.GetGUIThreadInfo.argtypes = [w.DWORD, c.POINTER(_GuiInfo)]
    api.IsWindowUnicode.argtypes = [w.HWND]
    api.GetKeyState.argtypes = [c.c_int]
    api.GetKeyState.restype = c.c_short
    api.MapVirtualKeyW.argtypes = [w.UINT,w.UINT]
    api.MapVirtualKeyW.restype = w.UINT
    return api


def _private(api, owner, root, desktop):
    def name(handle):
        buf = c.create_unicode_buffer(256)
        _require(handle and api.GetUserObjectInformationW(handle, 2, buf, c.sizeof(buf), c.byref(w.DWORD())))
        _require(buf.value)
        return buf.value

    # AppContainer threads may deny GetThreadDesktop to a different process.
    # Prove membership directly on the authenticated owner's desktop instead.
    desk = api.GetThreadDesktop(owner)
    _require(name(desk) == desktop)
    found = False

    @_Visit
    def visit(hwnd, _):
        nonlocal found
        found |= hwnd == root
        return True

    _require(api.EnumDesktopWindows(desk, visit, 0) and found)
    current = api.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
    _require(current)
    try:
        _require(name(current).casefold() != desktop.casefold())
    finally:
        _require(api.CloseDesktop(current))


def _hit(ui, root, field, tid, bounds, center):
    """Reject clipping and ambiguous siblings, then hit-test the entire client path."""
    g, edit = ui.gui, field.hwnd
    children = []
    g.EnumChildWindows(root, lambda h, _: children.append(h), None)
    _require(len(children) <= 1024)
    parents, rects = {}, {root: bounds}
    for child in children:
        if g.IsWindowVisible(child):
            ui._guard(root, child)
            parents[child] = g.GetParent(child)
            rects[child] = g.GetWindowRect(child)
    _require(parents.get(edit) == field.parent and native._box(rects[edit], bounds) == field.box)
    _require(native._clear(edit, root, parents, rects))
    current = child = edit
    while True:
        _require(tuple(ui.proc.GetWindowThreadProcessId(current)) == (tid, ui.pid) and g.IsWindowEnabled(current))
        x, y = g.ScreenToClient(current, center)
        _require(native._inside((x, y, x + 1, y + 1), g.GetClientRect(current)))
        _require(g.ChildWindowFromPointEx(current, (x, y), 1) == child)  # CWP_SKIPINVISIBLE
        if current == edit:
            _require(0 <= x < 32768 and 0 <= y < 32768)
            point = x | (y << 16)
        if current == root:
            return point, parents, rects
        child, current = current, parents[current]


class _Tool(_Snapshot):
    """One callback from the SDK pool. Its entire effect runs on the native owner loop."""

    def __init__(self, window, name, args, effect):
        super().__init__(window)
        self.loop = asyncio.get_running_loop()
        self.name, self.args, self.effect = name, args, effect
        self.activated = self.used = self.done = False
        self.closed = threading.Event()

    def activate(self, window_id):
        # Logical window selection only. Never activate a foreground window.
        _require(not self.closed.is_set() and not self.activated and window_id == self.window.window_id)
        self.activated = True
        return True

    async def _apply(self, name, args):
        _require(not self.closed.is_set() and self.activated and not self.used)
        self.used = True
        _require((name, args) == (self.name, self.args))
        self.effect(self.closed)
        self.done = True

    def _dispatch(self, name, *args):
        _require(not self.closed.is_set() and threading.get_native_id() != self.owner)
        pending = asyncio.run_coroutine_threadsafe(self._apply(name, args), self.loop)
        try:
            pending.result(timeout=30)
        finally:
            self.closed.set()

    def click(self, x, y, button, count):
        self._dispatch("click", x, y, button, count)

    def type_text(self, text):
        self._dispatch("type_text", text)

    async def run(self, **inputs):
        self.owner = threading.get_native_id()
        try:
            await _invoke(self, self.name, dict(pid=self.window.pid, window_id=self.window.window_id, **inputs))
            _require(self.done)
        finally:
            self.closed.set()


async def _fill(ui, window, field, value, desktop, gate, stopped, trace):
    owner, api = threading.get_native_id(), _user32()
    root, edit, g = window.hwnd, field.hwnd, ui.gui
    tid, pid = ui.proc.GetWindowThreadProcessId(root)
    _require(tid and pid == ui.pid)
    _private(api, owner, root, desktop)
    stamp = ui.identity()
    bounds = g.GetWindowRect(root)
    snapshot = _window(pid, root, bounds)
    left, top, right, bottom = g.GetWindowRect(edit)
    center = ((left + right) // 2, (top + bottom) // 2)
    scope = gate.action.scope
    layout = None

    def check(expected, *, focused=False, down=False):
        _require(threading.get_native_id() == owner and not stopped())
        _require(gate.started and gate.action.phase == "SENDING" and gate.action.scope == scope)
        _require(ui.identity() == stamp and ui.pid == pid and native._active(ui.windows()) == window)
        _require(g.GetWindowRect(root) == bounds and g.GetWindowRect(edit) == (left, top, right, bottom))
        hit = _hit(ui, root, field, tid, bounds, center)
        _require(layout is None or layout == hit)
        _require(native._class(g.GetClassName(edit)) == "edit" and api.IsWindowUnicode(edit))
        _require(g.GetWindowLong(edit, -16) == field.style and not field.style & 0x820)
        _require(not ui._send(edit, 0xD2) and ui._read(edit) == expected)  # EM_GETPASSWORDCHAR
        info = _GuiInfo(cbSize=c.sizeof(_GuiInfo))
        _require(api.GetGUIThreadInfo(tid, c.byref(info)))
        _require(info.hwndActive in (None, root) and not info.flags & 0x1E
                 and not info.hwndMenuOwner and not info.hwndMoveSize)
        _require(not info.hwndCapture or (down and info.hwndCapture == edit))
        _require(not focused or info.hwndFocus == edit)
        _private(api, owner, root, desktop)
        _require(not stopped())
        return hit, (info.hwndActive, info.hwndFocus)

    def before(closed, expected, **state):
        _require(not stopped() and not closed.is_set())
        gate()
        if not state.get("down"):
            # Focus and character callbacks can change an Edit's meaning
            # without changing its HWND, class, style or rectangle.
            controls, _ = ui.inspect(window, False)
            _require([f for f in controls if f.hwnd == edit] == [replace(field, value=expected)])
        hit, focus = check(expected, **state)
        if not state:  # Initial mouse down must still match the pre-click focus sample.
            _require(focus == initial_focus)
        _require(not closed.is_set())
        return hit[0]

    def click(closed):
        ui._send(edit, 0x201, 1, before(closed, ""))  # WM_LBUTTONDOWN
        ui._send(edit, 0x202, 0, before(closed, "", down=True))  # WM_LBUTTONUP
        check("", focused=True)

    def literal(closed):
        encoded = value.encode("utf-16-le")
        for offset in range(0, len(encoded), 2):
            prefix = encoded[:offset].decode("utf-16-le", "surrogatepass")
            char=int.from_bytes(encoded[offset:offset + 2],"little")
            # A directed WM_CHAR alone never runs WinForms KeyUp validators.
            # Only unmodified, printable alphanumerics have physical key events.
            # Punctuation, Unicode and every shortcut stay out of this path.
            vk=ord(chr(char).upper()) if char<128 and chr(char).isalnum() else 0
            scan=api.MapVirtualKeyW(vk,0) if vk and hasattr(api,"MapVirtualKeyW") else 0
            if scan:
                _require(0<scan<256)
                before(closed,prefix,focused=True)
                _require(not any(api.GetKeyState(k)&0x8000 for k in (16,17,18,91,92)))
                ui._send(edit,0x100,vk,(scan<<16)|1)
            before(closed, prefix, focused=True)
            ui._send(edit, 0x102,char,(scan<<16)|1)  # WM_CHAR
            if scan:
                before(closed,prefix+chr(char),focused=True)
                _require(not any(api.GetKeyState(k)&0x8000 for k in (16,17,18,91,92)))
                ui._send(edit,0x101,vk,c.c_int32(0xC0000001|(scan<<16)).value)
        check(value, focused=True)

    layout, initial_focus = check("")
    await _Tool(snapshot, "click", (*center, "left", 1), click).run(
        x=center[0] - snapshot.x, y=center[1] - snapshot.y)
    check("", focused=True)
    trace.append("click")
    await _Tool(snapshot, "type_text", (value,), literal).run(text=value)
    check(value, focused=True)
    trace.append("type_text")


def press_button(ui,window,field,role,*,desktop,gate,stopped,trace,recheck):
    """One SDK click to a live, approved push button. No coordinate is an authority."""
    from packages.swarm_agents.nocode_rules import button

    async def dispatch():
        owner,api=threading.get_native_id(),_user32()
        root,target,g=window.hwnd,field.hwnd,ui.gui
        tid,pid=ui.proc.GetWindowThreadProcessId(root)
        _require(tid and pid==ui.pid)
        _private(api,owner,root,desktop)
        stamp=ui.identity()
        bounds=g.GetWindowRect(root)
        snapshot=_window(pid,root,bounds)
        left,top,right,bottom=g.GetWindowRect(target)
        center=((left+right)//2,(top+bottom)//2)
        hit=_hit(ui,root,field,tid,bounds,center)

        def click(closed):
            _require(not stopped() and not closed.is_set() and threading.get_native_id()==owner)
            gate()
            current,_=ui.inspect(window,False)
            _require([f for f in current if f.hwnd==target]==[field])
            _require(recheck() is True)
            _require(ui.identity()==stamp and native._active(ui.windows())==window)
            _require(native._class(g.GetClassName(target))=="button"
                     and g.GetWindowLong(target,-16)==field.style and field.style & 15 in (0,1,11))
            _require(ui._read(target).replace("&","").strip()==field.label)
            _require(g.GetWindowRect(root)==bounds and _hit(ui,root,field,tid,bounds,center)==hit)
            info=_GuiInfo(cbSize=c.sizeof(_GuiInfo))
            _require(api.GetGUIThreadInfo(tid,c.byref(info)) and info.hwndActive in (None,root)
                     and not info.flags & 0x1E and not info.hwndMenuOwner and not info.hwndCapture)
            _private(api,owner,root,desktop)
            _require(not stopped() and not closed.is_set() and gate.action.phase=="SENDING")
            # The click may open a modal. Post once and inspect the app independently.
            g.PostMessage(target,0xF5,0,0)
            trace.append("click")

        await _Tool(snapshot,"click",(*center,"left",1),click).run(
            x=center[0]-snapshot.x,y=center[1]-snapshot.y)

    try:
        _require(isinstance(gate,WriteGate) and gate.started and gate.action.phase=="SENDING")
        attempt=object()
        _require(vars(gate).setdefault("_private_cua_attempt",attempt) is attempt)
        _require(type(desktop) is str and re.fullmatch("BeeStudio_[0-9a-f]{32}",desktop))
        _require(role in ("save","lookup","page") and field.enabled and field.kind=="button"
                 and not field.tool and not field.cell and not field.value and not native._dangerous(field.label)
                 and not native._sensitive(field.label) and button(field.label,role))
        _require(type(trace) is list and not trace and not stopped())
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(dispatch())
            return
    except Exception:
        raise CuaRefused("cua_button_unverified") from None
    raise CuaRefused("cua_button_unverified")


def input_text(ui, window, field, value, *, desktop, gate, stopped, trace) -> None:
    """Caller has matched this exact field/value to a consumed, single-field action."""
    try:
        _require(isinstance(gate, WriteGate) and gate.started and gate.action.phase == "SENDING")
        attempt = object()
        _require(vars(gate).setdefault("_private_cua_attempt", attempt) is attempt)
        _require(type(desktop) is str and re.fullmatch(r"BeeStudio_[0-9a-f]{32}", desktop))
        _require(type(value) is str and 0 < len(value) <= 1024 and value.isprintable())
        _require(field.enabled and field.kind == "text" and not field.cell and not field.tool
                 and field.value == "" and not native._input_risk(field.label))
        _require(type(trace) is list and not stopped())
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(_fill(ui, window, field, value, desktop, gate, stopped, trace))
            return
    except Exception:
        raise CuaRefused("cua_input_unverified") from None
    raise CuaRefused("cua_input_unverified") from None
