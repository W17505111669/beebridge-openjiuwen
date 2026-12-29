"""Native editable dropdowns have one input HWND and a separate label owner."""
import ctypes
from dataclasses import replace
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import desktop_adapter as adapter, desktop_fields, desktop_form, desktop_tabs
from packages.openjiuwen_legacy_mcp import legacy_observation as legacy
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
from test_desktop_hold import agent as agent


@pytest.fixture
def dialog(agent, monkeypatch):
    # Two native controls in the same dialog use the same private edit ID (1001).
    nodes = [
        Node("11", "Static", "Search Strin&g:", (.0292, .1349, .1684, .0558), parent_id="1", native_id="-1"),
        Node("12", "ComboBox", "", (.0292, .2047, .7003, .0744), (22, 88, 528, 32),
             parent_id="1", native_id="100", win_style=0x50010242),
        Node("13", "Edit", "", (.0332, .2116, .6578, .0605), (25, 91, 496, 26),
             parent_id="12", native_id="1001", win_style=0x50000380),
        Node("14", "Static", "Replace wit&h:", (.0292, .3302, .1605, .0558), parent_id="1", native_id="-1"),
        Node("15", "ComboBox", "", (.0292, .407, .7003, .0744), (22, 175, 528, 32),
             parent_id="1", native_id="101", win_style=0x50010242),
        Node("16", "Edit", "", (.0332, .414, .6578, .0605), (25, 178, 496, 26),
             parent_id="15", native_id="1001", win_style=0x50000380),
    ]
    edits = {12: 13, 15: 16}
    writes = []

    def combo_info(handle, pointer):
        info = pointer._obj
        info.hwndCombo = handle.value
        info.hwndItem = edits[handle.value]
        return True

    def send(handle, message, wparam, lparam):
        if message == 0x000C:  # WM_SETTEXT to the embedded Edit only
            writes.append((handle.value, ctypes.wstring_at(lparam)))
            for node in nodes:
                if int(node.control_id) == handle.value or edits.get(int(node.control_id)) == handle.value:
                    node.text = writes[-1][1]
            return 1
        return -1  # CB_FINDSTRINGEXACT has no matches, the history is empty.

    user = SimpleNamespace(GetComboBoxInfo=combo_info, IsWindowEnabled=lambda _: True,
                           IsChild=lambda root, child: child.value in edits.values(),
                           GetWindowLongW=lambda *_: 0x50000380)
    monkeypatch.setattr(agent.backend, "inspect_controls", lambda _: [replace(n) for n in nodes])
    monkeypatch.setattr(agent.backend, "_user32", user, raising=False)
    monkeypatch.setattr(agent.backend, "_send_message", send, raising=False)
    monkeypatch.setattr(agent.backend, "window_process_id", lambda _: 42, raising=False)
    window = (1, "Replace Text", (0, 0, 754, 430))
    monkeypatch.setattr(agent.backend, "find_window", lambda _: window)
    monkeypatch.setattr(agent.backend, "matching_windows", lambda _: [window], raising=False)
    monkeypatch.setattr(agent.backend, "owner_handle", lambda h: 9 if h == 1 else 0, raising=False)
    monkeypatch.setattr(agent.backend, "window_usable", lambda _: True, raising=False)
    monkeypatch.setattr(agent.backend, "_get_text", lambda _: "Replace Text", raising=False)
    monkeypatch.setattr(agent.backend, "_get_class_name", lambda h: "#32770" if h == 1 else "Notepad2", raising=False)
    monkeypatch.setattr(agent.backend, "_get_process_path", lambda _: "Notepad2.exe", raising=False)
    monkeypatch.setattr(legacy, "image_version", lambda *_: legacy.NOTEPAD2)
    monkeypatch.setattr(desktop_tabs, "read_pages", lambda *args, **kwargs: None)
    return SimpleNamespace(nodes=nodes, edits=edits, writes=writes,
                           scan=lambda: adapter.inspect_controls_hybrid(agent.backend, 1, (0, 0, 754, 430))[0])


def test_discovery_exposes_one_editor_per_native_label(agent, dialog):
    profile = adapter.inspect_desktop_window_to_profile("Demo", backend=agent.backend)
    assert [(s.control_name, s.control_type, s.automation_id, s.action) for s in profile.controls] == [
        ("Search String", "Edit", "13", "set_text"), ("Replace with", "Edit", "16", "set_text")]


async def test_empty_history_permits_text_only_in_verified_edits(agent, dialog):
    params = {"Replace with": "新内容", "Search String": "  text  "}
    args = dict(profile_id="demo", title_regex="Demo", goal="", params=params)
    preview = await agent.auto_run(**args, dry_run_dialog_cancel=True)
    assert preview.status == "DRY_RUN" and not preview.suggestions and not dialog.writes
    result = await agent.auto_run(**args)
    assert dialog.writes == [(16, "新内容"), (13, "  text  ")]
    assert result.readback_verified == {"Replace with": True, "Search String": True}
    assert not result.button_clicked and not result.menu_command_executed and not agent.backend.saved
    assert result.status != "COMPLETED"


@pytest.mark.parametrize("node, change", [
    (1, dict(win_style=0x50010243)),  # CBS_DROPDOWNLIST
    (1, dict(win_style=0x50010252)),  # owner-drawn
    (1, dict(class_name="WindowsForms10.COMBOBOX.app.0")),
    (1, dict(visible=False)), (1, dict(enabled=False)), (1, dict(read_only=True)),
    (1, dict(evidence_role="unverified")), (1, dict(text="different")),
    (2, dict(enabled=False)), (2, dict(read_only=True)), (2, dict(visible=False)),
    (2, dict(win_style=0x500003A0)),  # ES_PASSWORD
    (2, dict(parent_id="77")), (2, dict(native_id="11")),
    (2, dict(screen_bbox=(100, 100, 496, 26))),
])
def test_uncertain_or_protected_pair_does_not_become_a_free_text_input(agent, dialog, node, change):
    dialog.nodes[node] = replace(dialog.nodes[node], **change)
    controls = dialog.scan()
    assert {"12", "13"} <= {n.control_id for n in controls}
    with pytest.raises(WindowRefused):
        desktop_form.Form(agent, 1, controls, {}, None, lambda *_: {})


def test_standard_list_still_requires_an_exact_item(agent, dialog):
    dialog.nodes[1].win_style = 0x50010243
    del dialog.nodes[2]
    params = {"Search String": "not in list"}
    bindings, unresolved = desktop_fields.resolve(agent, dialog.scan(), params)
    assert not unresolved
    assert desktop_fields.invalid_choices(agent.backend, bindings, params) == ["Search String"]


@pytest.mark.parametrize("fault", ["different_item", "multiple_children", "different_process", "duplicate_hwnd"])
def test_unproven_edit_identity_preserves_both_controls(agent, dialog, fault):
    if fault == "different_item":
        dialog.edits[12] = 99
    elif fault == "multiple_children":
        dialog.nodes.append(replace(dialog.nodes[2], control_id="18"))
    elif fault == "different_process":
        agent.backend.window_process_id = lambda h: 43 if h == 13 else 42
    else:
        dialog.nodes.append(replace(dialog.nodes[0], control_id="12"))
    assert {"12", "13"} <= {n.control_id for n in dialog.scan()}


def test_parent_properties_remain_part_of_approval_and_pre_write_checks(agent, dialog):
    def observe():
        return desktop_form.Form(agent, 1, dialog.scan(), agent.backend.inspect_menu_tree(1), None, lambda *_: {})

    form = observe()
    assert form.matches(dialog.scan())
    dialog.nodes[1].screen_bbox = (23, 88, 528, 32)
    assert not form.matches(dialog.scan())
    assert form.binding() != observe().binding()
    dialog.nodes[1].native_id = "200"
    with pytest.raises(WindowRefused):
        form.matches(dialog.scan())


@pytest.mark.parametrize("name,enabled", [("Other field", True), ("Search String", False)])
def test_uia_conflict_on_inner_edit_still_blocks_the_form(agent, dialog, monkeypatch, name, enabled):
    # The UIA bounds match the editor only, not the outer dropdown.
    edit = dialog.nodes[2]
    edit.rel_bbox = (.04, .22, .55, .04)
    edit.screen_bbox = (30, 94, 414, 17)
    backend = object.__new__(adapter.Win32DesktopBackend)
    for name in ("inspect_controls", "_user32", "window_process_id", "matching_windows", "owner_handle",
                 "window_usable", "_get_text", "_get_class_name", "_get_process_path"):
        setattr(backend, name, getattr(agent.backend, name))
    monkeypatch.setattr(adapter, "is_uia_available", lambda: True)
    monkeypatch.setattr(adapter, "inspect_uia_controls",
                        lambda *_: [Node("uia:13", "UIA:Edit", name, edit.rel_bbox, enabled=enabled)])
    controls, _ = adapter.inspect_controls_hybrid(backend, 1, (0, 0, 754, 430))
    with pytest.raises(WindowRefused):
        desktop_form.Form(agent, 1, controls, {}, None, lambda *_: {})


@pytest.mark.parametrize("fault", [
    "version", "exe", "title", "class", "owner_class", "owner_pid", "no_owner", "duplicates", "other_id",
    "missing_group", "missing_edit", "other_label", "swapped_labels", "duplicate_label", "extra_input",
])
def test_only_complete_reviewed_replace_dialog_allows_free_text(agent, dialog, monkeypatch, fault):
    be = agent.backend
    if fault == "version":
        monkeypatch.setattr(legacy, "image_version", lambda *_: "other")
    elif fault == "exe":
        be._get_process_path = lambda _: "Other.exe"
    elif fault == "title":
        be._get_text = lambda _: "Find Text"
    elif fault == "class":
        be._get_class_name = lambda _: "Notepad2"
    elif fault == "owner_class":
        be._get_class_name = lambda _: "#32770"
    elif fault == "owner_pid":
        be.window_process_id = lambda h: 43 if h == 9 else 42
    elif fault == "no_owner":
        be.owner_handle = lambda _: 0
    elif fault == "duplicates":
        be.matching_windows = lambda _: [be.find_window(""), (88, "Replace Text", (0, 0, 100, 100))]
    elif fault == "other_id":
        dialog.nodes[4].native_id = "251"
    elif fault == "missing_group":
        del dialog.nodes[3:]
    elif fault == "missing_edit":
        dialog.nodes.pop()
    elif fault == "other_label":
        dialog.nodes[3].text = "Department:"
    elif fault == "swapped_labels":
        dialog.nodes[0].text, dialog.nodes[3].text = dialog.nodes[3].text, dialog.nodes[0].text
    elif fault == "duplicate_label":
        dialog.nodes.append(replace(dialog.nodes[3], control_id="22"))
    else:
        dialog.nodes.append(replace(dialog.nodes[5], control_id="22", parent_id="1", native_id="99"))
    assert {"12", "13"} <= {n.control_id for n in dialog.scan()}


@pytest.mark.parametrize("goal", ["", "File > Export"])
async def test_business_dropdown_rejects_non_list_value_before_edit_or_menu(agent, dialog, goal):
    dialog.nodes[0].text = "Department:"
    dialog.nodes[1].native_id = "251"
    dialog.nodes[3].text = "Location:"
    dialog.nodes[4].native_id = "252"
    send = agent.backend._send_message
    agent.backend._send_message = lambda h, m, w, message_lparam: 3 if m == 0x146 else send(h, m, w, message_lparam)
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal=goal,
                                  params={"Department": "Outside the list"})
    assert result.status == "INPUT_UNVERIFIED" and not dialog.writes and not agent.backend.saved


@pytest.mark.parametrize("goal,params", [
    ("File > Export", {"Search String": "abc"}), ("", {"Search": "abc"}),
    ("", {"Replace with": " "}), ("", {"Search String": "x"*129}),
])
async def test_reviewed_dialog_only_allows_exact_fill_requests(agent, dialog, goal, params):
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal=goal, params=params)
    assert result.status == "INPUT_UNVERIFIED" and not dialog.writes and not agent.backend.saved
