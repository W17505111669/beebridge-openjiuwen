"""Scrolled native controls stay addressable even when their marks are off the screenshot."""
import ctypes
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    DesktopControlNode as Node,
    DesktopDriftDetectedError,
    DesktopSnapshotTwin,
    Win32DesktopBackend,
    _pair_neighbor_label,
    inspect_desktop_window_to_profile,
)


def _profile(nodes):
    backend = SimpleNamespace(
        find_window=lambda _: (1, "grid", (0, 0, 100, 100)),
        inspect_controls=lambda _: nodes,
    )
    return inspect_desktop_window_to_profile("grid", backend=backend)


@pytest.mark.parametrize("x,y", [(1.12, .25), (.3, 1.2), (-.4, .4), (.5, -.3)])
def test_overlay_clips_visible_part_and_keeps_native_controls(x, y):
    image = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(image, format="PNG")
    nodes = [
        Node("1", "Edit", "", (x, y, .1, .08)),
        Node("2", "Button", "保存单据", (x, y + .1, .1, .08)),
        Node("3", "Edit", "part", (.94, .95, .1, .08)),
        Node("4", "Edit", "top", (-.02, -.03, .1, .08)),
    ]
    snap = DesktopSnapshotTwin().capture_frozen_twin(
        profile_id="grid", window_title="grid", window_rect=(0, 0, 100, 100),
        png_bytes=image.getvalue(), controls=nodes,
    )
    assert [(m["som_id"], m["label"], m["rel_bbox"]) for m in snap.som_marks] == [
        (1, "part", [.94, .95, .06, .05]),
        (2, "top", [0, 0, .08, .05]),
    ]
    assert {c.automation_id: c.rel_bbox for c in _profile(snap.controls).controls} == {
        n.control_id: n.rel_bbox for n in nodes
    }


@pytest.mark.parametrize("cls,caption", [("Button", "是"), ("uia:checkbox", "")])
def test_shared_checkbox_header_binds_rows_even_below_the_viewport(cls, caption):
    nodes = [
        Node("sku", "Static", "物料编码", (.2, .8, .15, .03)),
        Node("fragile", "Static", "易碎", (.4, .8, .15, .03)),
    ]
    checks = []
    for row, y in enumerate((.86, .95, 1.04), 1):
        check = Node(f"c{row}", cls, caption, (.4, y, .15, .04), win_style=3)
        checks.append(check)
        nodes.extend([
            Node(f"r{row}", "Static", f"0{row}", (.1, y, .05, .03)),
            Node(f"e{row}", "Edit", "", (.2, y, .15, .03)),
            check,
        ])
    labels = ["1行易碎", "2行易碎", "3行易碎"]
    assert [_pair_neighbor_label(n, nodes[::-1]) for n in checks] == labels
    specs = [c for c in _profile(nodes).controls if c.control_type == "CheckBox"]
    assert [c.control_name for c in specs] == labels
    assert [c.field_key for c in specs] == labels


def test_only_native_multiline_edits_get_multiline_flag():
    nodes = [
        Node("1", "Edit", "", (.1, .1, .2, .05), win_style=4),
        Node("2", "Edit", "", (.1, .2, .2, .05)),
        Node("3", "ComboBox", "", (.1, .3, .2, .05), win_style=4),
        Node("4", "uia:edit", "", (.1, .4, .2, .05), win_style=4),
    ]
    assert [c.multiline for c in _profile(nodes).controls] == [True, False, False, False]


@pytest.mark.parametrize("fallback", [False, True])
def test_win32_text_preserves_edge_spaces_and_newlines(fallback):
    original = "  编号  \r\n第二行  \r\n"

    def send_message(hwnd, msg, size, address):
        if msg == 0x000E:  # WM_GETTEXTLENGTH
            return 0 if fallback else len(original)
        assert msg == 0x000D  # WM_GETTEXT
        (ctypes.c_wchar * size).from_address(address).value = original
        return len(original)

    backend = Win32DesktopBackend.__new__(Win32DesktopBackend)
    backend._send_message = send_message
    backend._user32 = SimpleNamespace(
        GetWindowTextLengthW=lambda _: len(original),
        GetWindowTextW=lambda hwnd, buf, size: setattr(buf, "value", original),
    )
    assert backend._get_text(42) == original


@pytest.mark.parametrize("x,y", [(115, 25), (25, 115), (-15, 25), (25, -15)])
def test_scroll_target_is_not_redirected_to_a_viewport_edge(x, y):
    target = Node("2", "Edit", "", (x / 100, y / 100, .1, .1), (x, y, 10, 10))
    edge = Node("1", "Edit", "", (0, 0, 1, 1), (0, 0, 100, 100))
    backend = Win32DesktopBackend.__new__(Win32DesktopBackend)
    backend._window_rect = lambda _: (0, 0, 100, 100)
    backend.inspect_controls = lambda _: [edge, target]
    backend._user32 = SimpleNamespace(IsWindowEnabled=lambda _: True)
    assert backend._find_child_at_rel(42, *target.center_rel()) is target


def test_no_mouse_or_keyboard_fallback_for_offscreen_targets():
    backend = Win32DesktopBackend.__new__(Win32DesktopBackend)
    backend._find_child_at_rel = lambda *args, **kwargs: Node("1", "Static", "", (.2, 1.2, .1, .04))
    backend._focus_window = lambda _: pytest.fail("must not use the screen outside the window")
    backend._user32 = SimpleNamespace(IsWindowEnabled=lambda _: True, IsWindowVisible=lambda _: True,
                                      GetWindowLongW=lambda *_: 0)
    with pytest.raises(DesktopDriftDetectedError):
        backend.click_relative(42, .25, 1.22)
    with pytest.raises(DesktopDriftDetectedError):
        backend.set_control_text(42, .25, 1.22, "test")
