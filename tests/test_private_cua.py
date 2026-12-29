"""Real CUA tools and WriteGate, synthetic private desktop only."""

import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import cua_desktop, nocode_native as native
from packages.swarm_agents.runtime import Run, WriteGate

DESKTOP = "BeeStudio_" + "b" * 32


class Desktop:
    def __init__(self):
        self.owner = threading.get_native_id()
        self.window = native._Window(11, 0, True, "Form", "Test")
        self.field = native._Field("item", 22, 33, 0x50000080, "text", "Item", "",
                                   box=(.25, .25, .5, .125))
        self.rects = {11: (-200, 0, 200, 400), 33: (-150, 50, 150, 250), 22: (-100, 100, 100, 150)}
        self.parents = {22: 33, 33: 11}
        self.threads = {11: 71, 33: 71, 22: 71}
        self.desktops = {71: DESKTOP, self.owner: DESKTOP, 999: "Default"}
        self.enabled = {11, 33, 22}
        self.focus = self.active = self.capture = None
        self.unicode = True
        self.password = 0
        self.identity = 50
        self.windows = [self.window]
        self.text = bytearray()
        self.effects = []
        self.trace = []
        self.stop = False
        self.after = self.policy = lambda: None
        self.ui = native._Windows.__new__(native._Windows)
        self.ui.pid = 80
        self.ui.gui = self
        self.ui.proc = SimpleNamespace(GetWindowThreadProcessId=lambda h: (self.threads[h], 80))
        self.ui.identity = lambda: self.identity
        self.ui.windows = lambda: self.windows
        self.ui._send = self.send
        self.ui._read = lambda h: self.text.decode("utf-16-le", "surrogatepass")
        self.ui.inspect = lambda w, tables: ([replace(self.field, value=self.ui._read(22))], [])

    def EnumDesktopWindows(self, desk, visit, param):
        assert desk == self.owner
        if self.desktops[desk] == self.desktops[self.threads[11]]:
            visit(11, param)
        return True

    def GetThreadDesktop(self, tid):
        assert threading.get_native_id() == self.owner
        return tid

    def GetUserObjectInformationW(self, desk, kind, buf, size, needed):
        assert kind == 2
        buf.value = self.desktops[desk]
        return True

    def OpenInputDesktop(self, flags, inherit, access):
        return 999

    def CloseDesktop(self, handle):
        assert handle == 999
        return True

    def GetGUIThreadInfo(self, tid, info):
        assert threading.get_native_id() == self.owner and tid == 71
        info._obj.hwndFocus = self.focus
        info._obj.hwndActive = self.active
        info._obj.hwndCapture = self.capture
        return True

    def IsWindowUnicode(self, hwnd):
        return self.unicode

    def GetWindowRect(self, hwnd):
        return self.rects[hwnd]

    def GetClientRect(self, hwnd):
        lft, top, right, bottom = self.rects[hwnd]
        return 0, 0, right - lft - 4, bottom - top - 4

    def ScreenToClient(self, hwnd, point):
        lft, top, *_ = self.rects[hwnd]
        return point[0] - lft - 2, point[1] - top - 2

    def IsWindowVisible(self, hwnd):
        return hwnd in self.rects

    def IsWindowEnabled(self, hwnd):
        return hwnd in self.enabled

    def IsChild(self, root, hwnd):
        return root == 11 and hwnd in self.parents

    def GetAncestor(self, hwnd, kind):
        return 11

    def GetParent(self, hwnd):
        return self.parents[hwnd]

    def GetClassName(self, hwnd):
        return "WindowsForms10.EDIT.app.0" if hwnd == 22 else "Form"

    def GetWindowLong(self, hwnd, index):
        return 0x50000080

    def EnumChildWindows(self, root, visit, arg):
        for hwnd in self.parents:
            visit(hwnd, arg)

    def ChildWindowFromPointEx(self, hwnd, point, flags):
        return {11: 33, 33: 22, 22: 22}[hwnd]

    def send(self, hwnd, message, wparam=0, lparam=0):
        assert threading.get_native_id() == self.owner and hwnd == 22
        if message == 0xD2:
            return self.password
        self.effects.append((hwnd, message, wparam, lparam))
        if message == 0x201:
            self.focus = self.capture = hwnd
        elif message == 0x202:
            self.capture = None
        elif message == 0x102:
            self.text.extend(wparam.to_bytes(2, "little"))
        self.after()
        return 0

    def fill(self, value="北🐝"):
        from packages.openjiuwen_legacy_mcp import private_cua
        return private_cua.input_text(self.ui, self.window, self.field, value,
                                      desktop=DESKTOP, gate=self.gate,
                                      stopped=lambda: self.stop, trace=self.trace)


@pytest.fixture
def host(monkeypatch, tmp_path):
    from packages.openjiuwen_legacy_mcp import private_cua
    pytest.importorskip("openjiuwen.harness.tools.cua.desktop_tools")
    desk = Desktop()
    monkeypatch.setattr(private_cua, "_user32", lambda: desk)
    run = Run(tmp_path / "test.db", "test")
    assert run.claim(("test", "desk:test", "FILL", "sample"), "CREATE", "item") is None
    run.current.authorize("bound field", time.time() + 120)
    desk.gate = WriteGate(run.current, lambda: desk.policy())
    desk.gate()
    return desk


def test_scoped_tools_use_owner_thread_and_child_client_coordinates(monkeypatch, host):
    sdk = pytest.importorskip("openjiuwen.harness.tools.cua.desktop_tools")
    invoke = sdk.CuaDesktopTool.invoke
    calls = []

    async def track(tool, inputs):
        calls.append((tool.card.name, inputs))
        return await invoke(tool, inputs)

    monkeypatch.setattr(sdk.CuaDesktopTool, "invoke", track)
    assert host.fill() is None
    assert calls == [("click", dict(pid=80, window_id=11, x=200, y=125)),
                     ("type_text", dict(pid=80, window_id=11, text="北🐝"))]
    point = (23 << 16) | 98
    assert host.effects == [(22, 0x201, 1, point), (22, 0x202, 0, point),
                            (22, 0x102, 0x5317, 1), (22, 0x102, 0xD83D, 1), (22, 0x102, 0xDC1D, 1)]
    assert host.trace == ["click", "type_text"]


@pytest.mark.parametrize("unsafe", [
    "input", "worker", "target", "other_thread", "disabled_parent", "password", "blocked",
    "unicode", "existing", "style", "moved", "other_window", "menu", "hit", "overlap", "unstarted",
    "cancelled", "cell", "sensitive",
])
def test_refuses_unsafe_target_before_click(host, unsafe):
    if unsafe == "input":
        host.desktops[999] = DESKTOP
    elif unsafe == "worker":
        host.desktops[host.owner] = "Default"
    elif unsafe == "target":
        host.desktops[71] = "Default"
    elif unsafe == "other_thread":
        host.threads[22] = 72
    elif unsafe == "disabled_parent":
        host.enabled.remove(33)
    elif unsafe == "password":
        host.password = ord("*")
    elif unsafe == "blocked":
        host.windows.append(native._Window(44, 0, True, "Form", "Other"))
    elif unsafe == "unicode":
        host.unicode = False
    elif unsafe == "existing":
        host.text.extend(b"X\x00")
    elif unsafe == "style":
        host.GetWindowLong = lambda *_: host.field.style | 0x800
    elif unsafe == "moved":
        host.rects[22] = (-99, 100, 100, 150)
    elif unsafe == "other_window":
        host.active = 44
    elif unsafe == "menu":
        host.capture = 22
    elif unsafe == "hit":
        host.ChildWindowFromPointEx = lambda *_: 77
    elif unsafe == "overlap":
        host.rects[44] = host.rects[22]
        host.parents[44] = 33
        host.threads[44] = 71
    elif unsafe == "unstarted":
        host.gate.started = False
    elif unsafe == "cancelled":
        host.stop = True
    elif unsafe == "cell":
        host.field = replace(host.field, cell=(1, 1, "Item"))
    elif unsafe == "sensitive":
        host.field = replace(host.field, label="Password")
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill()
    assert host.effects == host.trace == []


@pytest.mark.parametrize("value", ["", "a\tb", "\r", "\x00", "a"*1025])
def test_refuses_control_keys_and_overlong_text(host, value):
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill(value)
    assert not host.effects


@pytest.mark.parametrize("drift", ["cancel", "focus", "value", "identity", "thread", "desktop", "policy"])
def test_rechecks_before_each_character_and_never_retries(host, drift):
    def change():
        if host.text:
            if drift == "cancel":
                host.stop = True
            elif drift == "focus":
                host.focus = 33
            elif drift == "value":
                host.text.clear()
            elif drift == "identity":
                host.identity += 1
            elif drift == "thread":
                host.threads[22] = 99
            elif drift == "desktop":
                host.desktops[999] = DESKTOP

    def policy():
        if drift == "policy" and host.text:
            raise PermissionError("private")

    host.after = change
    host.policy = policy
    with pytest.raises(cua_desktop.CuaRefused) as failure:
        host.fill()
    assert "private" not in str(failure.value)
    assert [event[1] for event in host.effects] == [0x201, 0x202, 0x102]
    assert host.trace == ["click"]
    host.text.clear()
    host.stop = False
    host.desktops[999] = "Default"
    host.threads[22] = 71
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill()
    assert len(host.effects) == 3


def test_click_without_confirmed_focus_refuses_all_typing(host):
    host.after = lambda: setattr(host, "focus", None)
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill()
    assert [m[1] for m in host.effects] == [0x201, 0x202]
    assert not host.trace


def test_root_on_authenticated_desktop_does_not_need_foreign_handle(host):
    host.ui.proc.GetWindowThreadProcessId = lambda hwnd: [host.threads[hwnd], host.ui.pid]
    host.GetThreadDesktop = lambda tid: host.owner if tid == host.owner else None
    host.fill("A")
    assert host.trace == ["click", "type_text"]


@pytest.mark.parametrize("change", ["id", "label", "password", "midway"])
def test_semantic_drift_on_the_same_hwnd_stops_before_next_character(host, change):
    def drift():
        if host.capture or (change == "midway" and not host.text):
            return
        def inspect(w, tables):
            new = {"id":"replacement"} if change=="id" else {"label":"Another caption"}
            return ([] if change=="password" else [replace(host.field,value=host.ui._read(22),**new)]), []
        host.ui.inspect = inspect
    host.after = drift
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill("AB")
    assert bytes(host.text) == (b"A\0" if change=="midway" else b"")


def test_policy_cancellation_immediately_before_dispatch(host):
    host.policy = lambda: setattr(host, "stop", True)
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill()
    assert not host.effects


def test_dishonest_sdk_success_without_delivery_is_refused(host, monkeypatch):
    from openjiuwen.harness.tools.cua import desktop_tools as sdk

    async def skip(tool, inputs):
        return sdk.ToolOutput(success=True, data={"content": "✅ OK"})

    monkeypatch.setattr(sdk.CuaDesktopTool, "invoke", skip)
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill()
    assert host.effects == host.trace == []


@pytest.mark.parametrize("drift", ["focus", "client", "parent"])
def test_change_during_policy_recheck_blocks_mouse_down(host, drift):
    def policy():
        if drift == "focus":
            host.focus = 33
        elif drift == "client":
            host.ScreenToClient = lambda h, point: (10, 10)
        else:
            host.rects[33] = (-151, 50, 150, 250)

    host.policy = policy
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill()
    assert not host.effects


@pytest.mark.parametrize("tamper", ["click", "type_text"])
def test_altered_sdk_dispatch_never_changes_target_or_literal(host, monkeypatch, tamper):
    from openjiuwen.harness.tools.cua import desktop_tools as sdk
    invoke = sdk.CuaDesktopTool.invoke

    async def change(tool, inputs):
        if tool.card.name == tamper:
            inputs["x" if tamper == "click" else "text"] = 0 if tamper == "click" else "different"
        return await invoke(tool, inputs)

    monkeypatch.setattr(sdk.CuaDesktopTool, "invoke", change)
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill()
    assert [m[1] for m in host.effects] == ([] if tamper == "click" else [0x201, 0x202])


def test_wrong_final_readback_never_reports_success(host):
    def lose_input():
        host.text.clear()

    host.after = lose_input
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill("A")
    assert host.trace == ["click"]
    assert [m[1] for m in host.effects] == [0x201, 0x202, 0x102]


async def test_nested_loop_refused_before_input(host):
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill()
    assert not host.effects


def test_printable_ascii_keys_notify_validators_without_shortcuts(host):
    host.GetKeyState=lambda key:0
    host.MapVirtualKeyW=lambda key,mode:30
    host.fill("A1@")
    assert [event[1] for event in host.effects]==[0x201,0x202,0x100,0x102,0x101,0x100,0x102,0x101,0x102]
    assert [e[2] for e in host.effects if e[1]==0x101]==[65,49]
    assert host.trace==["click","type_text"]


def test_pressed_modifier_stops_before_keydown(host):
    host.GetKeyState=lambda key:0x8000 if key==17 else 0
    host.MapVirtualKeyW=lambda key,mode:30
    with pytest.raises(cua_desktop.CuaRefused):
        host.fill("A")
    assert not [e for e in host.effects if e[1] in (0x100,0x101,0x102)]


@pytest.mark.parametrize("role,label,allowed",[("lookup","View records",True),("save","Save",True),
                                            ("save","Delete",False),("lookup","Save",False)])
def test_sdk_commit_click_restricted_and_single_use(host,role,label,allowed):
    from packages.openjiuwen_legacy_mcp import private_cua
    host.field=replace(host.field,kind="button",label=label)
    host.GetClassName=lambda hwnd:"Button"
    host.ui._read=lambda h:label
    host.ui.inspect=lambda w,t:([host.field],[])
    host.PostMessage=lambda h,m,a,b:host.effects.append((h,m,a,b))
    def press():
        private_cua.press_button(host.ui,host.window,host.field,role,desktop=DESKTOP,gate=host.gate,
                                 stopped=lambda:False,trace=host.trace,recheck=lambda:True)
    if allowed:
        press()
    with pytest.raises(cua_desktop.CuaRefused):
        press()
    assert host.effects==([(22,0xF5,0,0)] if allowed else [])
    assert host.trace==(["click"] if allowed else [])


def test_sibling_change_inside_desktop_sdk_blocks_dispatch(host):
    from packages.openjiuwen_legacy_mcp import private_cua
    host.field=replace(host.field,kind="button",label="Save")
    host.GetClassName=lambda hwnd:"Button"
    host.ui._read=lambda h:"Save"
    host.ui.inspect=lambda w,t:([host.field],[])
    host.PostMessage=lambda *args:host.effects.append(args)
    with pytest.raises(cua_desktop.CuaRefused):
        private_cua.press_button(host.ui,host.window,host.field,"save",desktop=DESKTOP,gate=host.gate,
                                 stopped=lambda:False,trace=host.trace,recheck=lambda: False)
    assert not host.effects
