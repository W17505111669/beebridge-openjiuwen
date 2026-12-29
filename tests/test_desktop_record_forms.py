"""Transitions from an independent register and from native drop-down selections."""
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from packages.openjiuwen_legacy_mcp import desktop_actions as actions, desktop_fields
from packages.openjiuwen_legacy_mcp import desktop_combo, desktop_form, legacy_observation
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
from test_desktop_hold import agent as agent


async def test_selection_in_blank_goal_does_not_require_a_commit_button(agent, monkeypatch):
    win = agent.backend
    win.vendor = ""
    selected = []
    original = win.inspect_controls

    def controls(hwnd):
        return original(hwnd)[:3] + [
            Node("4", "Static", "Category", (.05, .50, .18, .07)),
            Node("5", "ComboBox", selected[-1] if selected else "", (.25, .50, .35, .07))]

    monkeypatch.setattr(win, "inspect_controls", controls)
    monkeypatch.setattr(desktop_fields, "combo_index", lambda *_: 0)
    monkeypatch.setattr(desktop_fields, "set_combo", lambda _, node, value: selected.append(value) or True)
    agent.standalone_steps = True
    out = await agent.auto_run(profile_id="demo", title_regex="Demo", goal="",
                               params={"Vendor": "Ocean", "Category": "North"})
    assert selected == ["North"] and not win.saved and not out.save_attempted
    assert win.vendor == "Ocean" and out.readback_verified == {"Vendor": True, "Category": True}


def test_only_the_os_proven_item_of_a_populated_combo_is_a_single_select():
    combo = Node("22", "WindowsForms10.COMBOBOX.app.0", "", (.3, .2, .4, .1), (50, 12, 100, 20),
                 parent_id="1", win_style=0x242)
    edit = Node("23", "Edit", "", (.31, .2, .3, .08), (52, 14, 78, 16), parent_id="22")
    title = Node("19", "Static", "Type", (.1, .2, .15, .1), parent_id="1")

    def identify(handle, info):
        info._obj.hwndCombo, info._obj.hwndItem = handle.value, 23
        return True

    user = NS(GetComboBoxInfo=identify, IsChild=lambda *_: True)
    be = NS(_user32=user, window_process_id=lambda _: 10, _send_message=lambda *args: 3)
    def scan(child):
        return desktop_combo.collapse_native_edits(be, 1, [combo, child, title])
    observed = scan(edit)
    assert [n.control_id for n in observed] == ["22", "19"]
    form = desktop_form.Form(NS(backend=be), 1, observed, {}, None, lambda *_: {})
    assert form.labels == {"22": "Type"}
    for bad in (replace(edit, control_id="24"), replace(edit, text="unexpected"),
                replace(edit, read_only=True), replace(edit, win_style=0x20),
                replace(edit, screen_bbox=(5, 5, 20, 5))):
        assert len(scan(bad)) == 3
    be._send_message = lambda *_: 0
    assert len(scan(edit)) == 3


def test_standalone_new_action_on_list_requires_no_other_inputs_or_competing_entry():
    button = Node("8", "Button", "Add item", (.1, .2, .2, .1))
    assert actions.list_entry([button]) == button
    for extra in (replace(button, control_id="10", text="New"), replace(button, control_id="11", text="Add record"),
                  Node("4", "Edit", "", (.1, .4, .2, .1)), Node("5", "ComboBox", "", (.1, .4, .2, .1))):
        with pytest.raises(WindowRefused):
            actions.list_entry([button, extra])
    for label in ("Add", "Add and send", "Save", "Delete", "New order and pay"):
        with pytest.raises(WindowRefused):
            actions.list_entry([replace(button, text=label)])


@pytest.mark.parametrize("title,text", [
    ("Error", "Failed to load report data or there is no data. Please try again."),
    ("Warning", "Customer text file not found."),
])
def test_missing_input_diagnostic_is_never_a_start_form(title, text):
    controls = [Node("9", "Static", text, (.1, .1, .6, .1)), Node("8", "Button", "OK", (.1, .5, .2, .1))]
    with pytest.raises(WindowRefused) as refused:
        legacy_observation.reject_startup(title, controls)
    assert refused.value.status == "APP_STARTUP_BLOCKED"
    legacy_observation.reject_startup("Catalog", controls)


def test_dates_and_unmapped_selections_cannot_be_silently_omitted_from_a_save():
    form = NS(original={"1":""}, labels={"1":"Vendor"}, approved={"1":"Alice"},
              shape={"6":{"visible":True, "class_name":"WindowsForms10.SysDateTimePick32.app.0"}})
    assert not actions.complete(form)


def test_only_public_categories_can_enter_a_persisted_profile():
    assert desktop_combo.public_options(("Yes", "No")) == ["Yes", "No"]
    assert desktop_combo.public_options(("Yes", "No", "n/a")) == ["Yes", "No", "n/a"]
    for options in (("Yes", "Yes"), ("yes", "Yes"), ("Alice", "Bob"), ("Approve", "Pay"), ("",)):
        assert not desktop_combo.public_options(options)


def test_anonymous_winforms_container_is_not_a_quantity_editor():
    from packages.openjiuwen_legacy_mcp.desktop_adapter import is_input_candidate
    panel = Node("42", "WindowsForms10.Window.8.app.0", "", (.2, .5, .25, .05))
    assert not is_input_candidate(panel)


def test_multiline_feedback_below_a_date_picker_is_not_the_date_field():
    from packages.openjiuwen_legacy_mcp.desktop_adapter import _pair_neighbor_label
    label = Node("1", "Static", "Start date*", (.1, .5, .2, .03))
    date = Node("2", "WindowsForms10.SysDateTimePick32.app.0", "2026", (.31, .5, .32, .03))
    box = Node("3", "Edit", "Messages for you", (.31, .57, .34, .04), win_style=4)
    assert not _pair_neighbor_label(box, [label, date, box])
    above = replace(label, control_id="4", rel_bbox=(.1, .455, .22, .025), text="Category")
    assert not _pair_neighbor_label(box, [above, label, date, box])


def test_receipt_button_must_still_match_the_single_registered_action():
    button = Node("8", "Button", "保存记录", (.1, .2, .2, .1))
    spec = NS(control_type="Button", control_name=button.text, action="click", high_risk=False)
    profile = NS(controls=[spec], high_risk_actions=[], window_binding="pinned")
    assert actions.receipt_target(profile, [button], button.text) == button
    for row in ([replace(button, text="保存并付款")], [replace(button, enabled=False)],
                [button, replace(button, control_id="9", text="提交")], [replace(button,win_style=3)]):
        with pytest.raises(WindowRefused):
            actions.receipt_target(profile, row, button.text)
    with pytest.raises(WindowRefused):
        actions.receipt_target(profile, [button], "保存")


@pytest.mark.parametrize("change,ok", [
    ("正在录入 · 修改后需重新审核", True),
    ("已保存 · 操作成功", False),
    ("正在录入 · 金额 9000", False),
    ("正在录入 · 提交后自动支付", False),
    ("正在录入 · 已通过审核", False),
    ("正在录入 · 账户变更", False),
])
def test_one_passive_draft_status_may_follow_a_verified_edit(change, ok):
    label = Node("1", "Static", "City", (.1, .2, .1, .06))
    edit = Node("2", "Edit", "", (.25, .2, .3, .06))
    status = Node("3", "Static", "待提交 · 需人工核对", (.1, .7, .8, .05))
    nodes = [label, edit, status]
    form = desktop_form.Form(NS(backend=None), 1, nodes, {}, None, lambda *_: {})
    form.approved["2"] = "Berlin"
    assert not form.matches([label, edit, replace(status, text=change)])
    form.edit(edit, "Berlin")
    new = [label, replace(edit, text="Berlin"), replace(status, text=change)]
    assert not form.matches([*new, replace(label, control_id="7")])
    assert not form.matches([label, edit, new[-1]])
    assert form.matches(new) is ok
    assert not form.matches([*new[:2], replace(status, text="正在录入 · 草稿已变更")])
