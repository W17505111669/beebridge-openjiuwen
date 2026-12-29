"""Native empty tab strip beside a search toolbar, with no real desktop access."""
import ctypes
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import desktop_adapter as adapter, desktop_tabs as tabs, desktop_uia as uia
from test_desktop_hold import DesktopControlNode as Node, agent as agent


@pytest.fixture
def toolbar(monkeypatch, agent):
    # The visible scan omits the empty tab strip. Native enumeration includes it.
    controls = [
        Node("2", "ReBarWindow32", "", (.01, .02, .98, .03), parent_id="1"),
        Node("3", "ToolbarWindow32", "", (.01, .02, .98, .03), parent_id="2"),
        Node("4", "Static", "页码:", (.06, .03, .03, .01), parent_id="3"),
        Node("5", "Edit", "0", (.09, .03, .04, .01), parent_id="3"),
        Node("6", "Static", "查找:", (.29, .03, .03, .01), parent_id="3"),
        Node("7", "Edit", "", (.32, .03, .15, .01), parent_id="3"),
    ]
    native = {int(n.control_id): (int(n.parent_id), n.class_name) for n in controls}
    native.update({8: (1, "Caption"), 9: (8, "SysTabControl32")})
    state = SimpleNamespace(controls=controls, native=native, count=0, visible=False, hidden=set())

    def enumerate_children(hwnd, callback, param):
        for child in native:
            callback(child, param)
        return True

    def owner(hwnd, pid):
        pid._obj.value = 42
        return 1

    def class_name(hwnd, buf, size):
        buf.value = native[hwnd.value][1]
        return len(buf.value)

    def send(hwnd, message, size, address, flags, timeout, result):
        assert (hwnd.value, message) == (9, 0x1304)
        if state.count is None:
            return 0
        result._obj.value = state.count
        return 1

    monkeypatch.setattr(tabs, "sys", SimpleNamespace(platform="win32"))
    if not hasattr(ctypes, "WINFUNCTYPE"):
        monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    agent.backend.inspect_controls = lambda hwnd: controls
    agent.backend._user32 = SimpleNamespace(
        EnumChildWindows=enumerate_children, GetParent=lambda h: native[h.value][0],
        GetClassNameW=class_name, GetWindowThreadProcessId=owner,
        IsWindowVisible=lambda h: state.visible if h.value == 9 else h.value < 10 and h.value not in state.hidden,
        IsWindowEnabled=lambda h: True, SendMessageTimeoutW=send,
    )
    return state


@pytest.mark.parametrize("goal", ["", "Save", "File > Export", "下一页", "unknown action"])
async def test_preview_distinguishes_fill_only_search_from_any_action(agent, hybrid, goal):
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal=goal,
                                  params={"查找": "sample"}, dry_run_dialog_cancel=True)
    assert result.status == "DRY_RUN"
    assert not result.fields_updated and not agent.backend.saved
    if goal:
        assert any("标签页" in note for note in result.suggestions)
    else:
        assert result.suggestions == []


@pytest.mark.parametrize("change", [
    "visible", "nonempty", "timeout", "panel", "other_tab", "hidden_edit", "reparented",
    "outside_toolbar", "readonly", "unverified", "wrong_label", "advertised",
    "duplicate_id", "disappearing_edit", "uia_tab", "wrapped_tab",
])
def test_search_stays_blocked_without_proof_of_an_empty_strip_and_separate_toolbar(agent, toolbar, hybrid, change):
    if change == "visible":
        toolbar.visible = True
    elif change == "nonempty":
        toolbar.count = 1
    elif change == "timeout":
        toolbar.count = None
    elif change == "panel":
        toolbar.native[10] = (9, "HiddenPanel")
    elif change == "other_tab":
        toolbar.native[10] = (1, "WindowsForms10.SysTabControl32.app.123")
    elif change == "hidden_edit":
        toolbar.native[10] = (1, "Edit")
    elif change == "reparented":
        toolbar.native[7] = (1, "Edit")
    elif change == "outside_toolbar":
        toolbar.native[3] = (2, "Panel")
    elif change == "readonly":
        toolbar.controls[-1].read_only = True
    elif change == "unverified":
        toolbar.controls[-1].evidence_role = "unverified"
    elif change == "wrong_label":
        next(n for n in toolbar.controls if n.control_id == "6").text = "金额:"
    elif change == "advertised":
        toolbar.controls.append(Node("9", "SysTabControl32", "", (.02, .01, .80, .02)))
    elif change == "duplicate_id":
        toolbar.controls[-1].control_id = "5"
    elif change == "disappearing_edit":
        toolbar.hidden.add(7)
    elif change == "uia_tab":
        toolbar.controls.append(Node("uia:tab", "UIA:TabItem", "账目", (.02, .01, .80, .02)))
    elif change == "wrapped_tab":
        toolbar.native[9] = (8, "WindowsForms10.SysTabControl32.app.123")
    assert tabs.plan(1, agent.backend, agent.backend.inspect_controls(1), {"查找": "sample"}, "").blocked


@pytest.mark.parametrize("params", [{}, {"页码": "1"}, {"查找": "a", "金额": "63000"},
                                    {"查找": 3}, {"页::查找": "a"}])
def test_empty_strip_is_not_a_general_exemption(agent, hybrid, params):
    assert tabs.plan(1, agent.backend, agent.backend.inspect_controls(1), params, "").blocked
    with pytest.raises(ValueError):
        tabs.read_pages(agent.backend, 1)


@pytest.mark.parametrize("value", ["", "AB\x00CD", "A\nB", "x" * 129, "词" * 128])
def test_toolbar_search_only_allows_short_printable_text(agent, hybrid, value):
    plan = tabs.plan(1, agent.backend, agent.backend.inspect_controls(1), {"查找": value}, "")
    if value == "词" * 128:
        assert plan is None
    else:
        assert plan.blocked


@pytest.fixture
def hybrid(monkeypatch, agent, toolbar):
    # Blank Static frames precede their nearly coincident native edits in Z-order.
    nodes = toolbar.controls
    nodes[1].native_id = "1010"
    for n in nodes:
        n.screen_bbox = tuple(round(2000 * v) for v in n.rel_bbox)
    for index, handle in [(5, 12), (3, 11)]:
        n = nodes[index]
        n.native_id = "0"
        x, y, w, h = n.screen_bbox
        frame = x - 1, y - 1, w + 2, h + 2
        nodes.insert(index, Node(str(handle), "Static", "", tuple(v / 2000 for v in frame),
                                 screen_bbox=frame, parent_id="3"))
        toolbar.native[handle] = (3, "Static")

    parent = SimpleNamespace(ControlTypeName="ToolBarControl", ClassName="ToolbarWindow32",
                             NativeWindowHandle=3, AutomationId="1010", IsEnabled=True, IsOffscreen=False)
    def item(hwnd, box, value=""):
        x, y, w, h = box
        pattern = SimpleNamespace(Value=value, IsReadOnly=False)
        return SimpleNamespace(ControlTypeName="EditControl" if hwnd else "ButtonControl",
                               NativeWindowHandle=hwnd, ClassName="Edit" if hwnd else "",
                               AutomationId="", Name="" if hwnd else "打开", IsEnabled=True,
                               IsOffscreen=False, IsPassword=False, GetParentControl=lambda: parent,
                               BoundingRectangle=SimpleNamespace(left=x, top=y, right=x+w, bottom=y+h),
                               GetPattern=lambda _: pattern)

    page = item(5, nodes[4].screen_bbox, "0")
    search = item(7, nodes[-1].screen_bbox)
    button = item(0, (20, 40, 40, 38))
    children = [page, search, button]
    parent.GetChildren = lambda: children
    fake = SimpleNamespace(PatternId=SimpleNamespace(ValuePattern=1), UIAutomationInitializerInThread=nullcontext,
                           ControlFromHandle=lambda _: SimpleNamespace(GetChildren=lambda: [parent]))
    monkeypatch.setattr(uia, "auto", fake)
    monkeypatch.setattr(uia, "is_uia_available", lambda: True)
    monkeypatch.setattr(adapter, "is_uia_available", lambda: True)
    backend = object.__new__(adapter.Win32DesktopBackend)
    backend.inspect_controls = lambda hwnd: [replace(n) for n in nodes]
    agent.backend.inspect_controls = lambda hwnd: adapter.inspect_controls_hybrid(backend, hwnd, (0, 0, 2000, 2000))[0]
    return SimpleNamespace(children=children, button=button, search=search, parent=parent, page=page)


@pytest.mark.parametrize("change", [
    "none", "action", "tab", "unknown", "other_button", "overlap", "no_button", "wrong_parent",
    "different_id", "different_box", "readonly", "missing_pattern", "disabled", "other_value",
    "wrong_label", "wrong_class", "duplicate", "password", "handle_changed", "other_command", "other_page",
    "no_uia", "button_overlap", "bound_extra",
])
async def test_only_proven_toolbar_mirrors_and_one_passive_button_allow_search(agent, toolbar, hybrid, change):
    search = hybrid.search
    if change == "tab":
        toolbar.count = 1
    elif change == "unknown":
        hybrid.children.append(SimpleNamespace(**(vars(hybrid.button) | {"ControlTypeName": "CheckBoxControl"})))
    elif change == "other_button":
        hybrid.children.append(hybrid.button)
    elif change == "overlap":
        hybrid.button.BoundingRectangle = search.BoundingRectangle
    elif change == "no_button":
        hybrid.children.remove(hybrid.button)
    elif change == "wrong_parent":
        hybrid.parent.NativeWindowHandle = 222
    elif change == "different_id":
        search.NativeWindowHandle = 222
    elif change == "different_box":
        search.BoundingRectangle.left += 1
    elif change == "readonly":
        search.GetPattern(1).IsReadOnly = True
    elif change == "missing_pattern":
        search.GetPattern = lambda _: None
    elif change == "disabled":
        search.IsEnabled = False
    elif change == "other_value":
        search.GetPattern(1).Value = "different"
    elif change == "wrong_label":
        hybrid.page.Name = "金额"
    elif change == "wrong_class":
        search.ClassName = "ComboBox"
    elif change == "duplicate":
        hybrid.children.append(search)
    elif change == "password":
        search.IsPassword = True
    elif change == "other_command":
        hybrid.button.Name = "付款"
    elif change == "other_page":
        toolbar.controls[4].text = "1"
        hybrid.page.GetPattern(1).Value = "1"
    elif change == "no_uia":
        hybrid.children.clear()
    elif change == "button_overlap":
        toolbar.controls.append(Node("13", "Static", "", (.01, .02, .02, .019), parent_id="3"))
    elif change == "bound_extra":
        hybrid.children.append(SimpleNamespace(**(vars(hybrid.button) | {"AutomationId": "extra"})))
    elif change == "handle_changed":
        pattern = search.GetPattern(1)
        def changed(_):
            search.NativeWindowHandle = 222
            return pattern
        search.GetPattern = changed
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal="打开" if change == "action" else "",
                                  params={"查找": "sample"}, dry_run_dialog_cancel=True)
    assert result.status == "DRY_RUN" and not agent.backend.saved and not result.fields_updated
    if change == "none":
        assert result.suggestions == []
        controls = agent.backend.inspect_controls(1)
        button, = [n for n in controls if n.class_name == "UIA:Button"]
        assert button.read_only and button.evidence_role == "unverified"
    else:
        assert result.suggestions


@pytest.mark.parametrize("drift", ["none", "tab_loaded", "new_handle"])
async def test_fill_only_observation_needs_the_same_verified_window(agent, toolbar, hybrid, drift):
    def send(target, message, size, pointer):
        assert (target.value, message) == (7, 0x000C)
        value = ctypes.wstring_at(pointer)
        toolbar.controls[-1].text = value
        hybrid.search.GetPattern(1).Value = value
        if drift == "tab_loaded":
            toolbar.count = 1
        if drift == "new_handle":
            hybrid.search.NativeWindowHandle = 222
        return 1

    agent.backend._user32.GetWindowLongW = lambda *_: 0
    agent.backend._user32.IsChild = lambda *_: True
    agent.backend._send_message = send
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal="", params={"查找": "sample"})
    assert not agent.backend.saved and not result.button_clicked and not result.menu_command_executed
    row, = result.field_observations
    assert row["field"] == "查找" and row["attempted"]
    if drift == "none":
        assert result.status == "UNVERIFIED"
        assert result.readback_verified == {"查找": True}
        assert row["verified"] is True and row["changed"] is True
    else:
        assert row["verified"] is None and row["changed"] is None


def test_replaced_uia_editor_is_rejected_before_reading_its_value(agent, hybrid):
    class Replacement:
        IsReadOnly = False

        @property
        def Value(self):
            pytest.fail("A different control's value must not be read")

    def replace_control(_):
        hybrid.search.NativeWindowHandle = 222
        return Replacement()

    hybrid.search.GetPattern = replace_control
    controls = agent.backend.inspect_controls(1)
    assert tabs.plan(1, agent.backend, controls, {"查找": "sample"}, "").blocked


async def test_other_windows_cannot_lose_an_unverified_toolbar_button_to_a_bound_overlay(agent, toolbar, hybrid):
    del toolbar.native[9]  # No tab protection in this unrelated form.
    overlay = SimpleNamespace(**(vars(hybrid.button) | {"AutomationId": "other", "Name": "保存"}))
    uia.auto.ControlFromHandle = lambda _: SimpleNamespace(GetChildren=lambda: [overlay, hybrid.parent])
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal="保存",
                                  params={"查找": "sample"}, dry_run_dialog_cancel=True)
    assert result.suggestions and not agent.backend.saved
