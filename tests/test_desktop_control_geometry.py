"""Desktop discovery and write protection. Set FORMLAB_DIR for isolated Windows checks."""
from __future__ import annotations

import ctypes
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import desktop_uia

from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    DesktopControlNode as Node,
    DesktopDriftDetectedError,
    Win32DesktopBackend,
    _pair_neighbor_label,
    inspect_desktop_window_to_profile,
)


def test_native_labels_beat_ocr_and_preserve_chinese_keys() -> None:
    nodes = [
        Node("1", "STATIC", "1行物料编码", (.1, .2, .11, .03)),
        Node("2", "Edit", "00012", (.23, .2, .10, .03)),
        Node("3", "STATIC", "1行amount", (.35, .2, .1, .03)),
        Node("4", "Edit", "", (.47, .2, .10, .03)),
    ]
    profile = inspect_desktop_window_to_profile("demo", backend=SimpleNamespace(
        find_window=lambda _: (1, "demo", (0, 0, 1000, 800)), inspect_controls=lambda _: nodes,
    ), ocr_words=[{"text": "干扰", "rel_bbox": [.14, .2, .09, .03]}])
    assert [c.field_key for c in profile.controls] == ["1行物料编码", "1行amount"]


def test_shared_headers_match_by_geometry_in_any_enumeration_order() -> None:
    nodes = [
        Node("1", "Static", "品名 *", (.2, .1, .15, .03)),
        Node("2", "Static", "账面数 · 只读", (.4, .1, .15, .03)),
        Node("3", "Edit", "", (.2, .16, .15, .03)),
        Node("4", "Edit", "30", (.4, .16, .15, .03), win_style=0x800),
        Node("5", "Edit", "", (.2, .23, .15, .03)),
        Node("6", "Edit", "10", (.4, .23, .15, .03), win_style=0x800),
        Node("ocr:1", "Static", "30", (.2, .23, .15, .03)),
    ]
    assert _pair_neighbor_label(nodes[5], nodes[::-1]) == "2行账面数"
    assert _pair_neighbor_label(nodes[2], nodes) == "1行品名"
    assert nodes[5].read_only and not nodes[2].read_only


def test_ambiguous_header_is_not_assigned() -> None:
    nodes = [
        Node("1", "Static", "品名", (.2, .1, .15, .03)),
        Node("2", "Static", "数量", (.2, .1, .15, .03)),
        Node("3", "Edit", "", (.2, .16, .15, .03)),
    ]
    assert _pair_neighbor_label(nodes[2], nodes) == ""


def test_two_column_form_without_repeated_rows_is_not_a_grid() -> None:
    nodes = [
        Node("1", "Static", "姓名", (.2, .1, .15, .03)),
        Node("2", "Static", "部门", (.4, .1, .15, .03)),
        Node("3", "Edit", "", (.2, .16, .15, .03)),
        Node("4", "Edit", "", (.4, .16, .15, .03)),
    ]
    assert _pair_neighbor_label(nodes[3], nodes) == "部门"


def test_ambiguous_left_labels_do_not_depend_on_enumeration_order() -> None:
    nodes = [
        Node("1", "Static", "单价", (.2, .1, .15, .03)),
        Node("2", "Static", "数量", (.2, .1, .15, .03)),
        Node("3", "Edit", "", (.4, .1, .15, .03)),
    ]
    assert _pair_neighbor_label(nodes[2], nodes) == ""


@pytest.mark.parametrize("cls", ["RichEdit50W", "WindowsForms10.EDIT.app.0.1234", "TMaskEdit"])
def test_native_edit_variants_honor_read_only(cls: str) -> None:
    assert Node("1", cls, "42", (0, 0, .2, .1), win_style=0x800).read_only
    assert not Node("2", "Button", "OK", (0, 0, .2, .1), win_style=0x800).read_only


def test_uia_read_only_blocks_keyboard_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    pattern = SimpleNamespace(IsReadOnly=True, Value="30")
    edit = SimpleNamespace(ControlTypeName="EditControl", AutomationId="book", Name="账面数",
                           BoundingRectangle=SimpleNamespace(left=10, top=10, right=150, bottom=45),
                           GetPattern=lambda _: pattern, SetFocus=lambda: None)
    fake = SimpleNamespace(
        PatternId=SimpleNamespace(ValuePattern=1),
        UIAutomationInitializerInThread=nullcontext,
        ControlFromHandle=lambda _: SimpleNamespace(GetChildren=lambda: [edit]),
        SendKeys=lambda value, **kwargs: setattr(pattern, "Value", value),
    )
    monkeypatch.setattr(desktop_uia, "auto", fake)
    monkeypatch.setattr(desktop_uia, "is_uia_available", lambda: True)
    assert not desktop_uia.uia_set_text(1, "账面数", "88")
    assert pattern.Value == "30"
    assert desktop_uia.inspect_uia_controls(1, (0, 0, 400, 400))[0].read_only


@pytest.mark.skipif(sys.platform != "win32" or not os.getenv("FORMLAB_DIR"), reason="requires FormLab")
@pytest.mark.parametrize("template,scenario", [
    ("purchase", "grid"), ("stock", "grid"), ("purchase", "locked"), ("employee", "base"),
    ("purchase", "base"), ("expense", "grid"),
])
def test_formlab_native(tmp_path: Path, template: str, scenario: str) -> None:
    lab = Path(os.environ["FORMLAB_DIR"])
    filename = template + ".json"
    spec = json.loads((lab / "source/templates" / filename).read_text(encoding="utf-8-sig"))
    spec["name"] += " [geometry]"
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / filename).write_text(json.dumps(spec, ensure_ascii=False), encoding="utf8")
    title = f"FormLab · {spec['name']} — 桌面自动化测试台"
    backend = Win32DesktopBackend()
    user32 = ctypes.windll.user32
    assert not user32.FindWindowW(None, title)
    process = subprocess.Popen([str(lab / "FormLab.exe"), "--template", template,
                                "--data", str(tmp_path), "--scenario", scenario])
    try:
        for _ in range(100):
            hwnd = user32.FindWindowW(None, title)
            if hwnd:
                break
            time.sleep(.05)
        time.sleep(.45)
        pid = ctypes.c_ulong()
        assert hwnd and user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value == process.pid
        controls = backend.inspect_controls(hwnd)
        profile = inspect_desktop_window_to_profile("^" + re.escape(title) + "$", backend=backend)
        keys = {c.field_key for c in profile.controls}
        if template == "employee":
            assert {"用工类型_全职", "用工类型_实习", "领用电脑", "入职日期", "补充说明"} <= keys
            assert "登记来源" not in keys
        elif scenario != "locked":
            expected = [f["label"] for f in spec["fields"]]
            expected += [None if col.get("readOnly") else f"{row}行{col['label']}"
                         for row in range(1, 4) for col in spec["columns"]]
            actual = {user32.GetDlgCtrlID(int(c.automation_id)): c.field_key
                      for c in profile.controls if c.action == "set_text"}
            assert actual == {1000 + i: label for i, label in enumerate(expected) if label}
        else:
            locked = next(n for n in controls if n.text == "北辰文具" and n.class_name.lower() == "edit")
            assert process.poll() is None and user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value == process.pid
            with pytest.raises(DesktopDriftDetectedError):
                backend.set_control_text(hwnd, *locked.center_rel(), "测试改写")
            assert backend.read_control_text(hwnd, "", locked.control_id) == "北辰文具"
            assert "供应商" not in keys and "采购部门" not in keys
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)
