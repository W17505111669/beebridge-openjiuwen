"""Independent, multilingual record forms and documents with no title bar text."""
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from packages.openjiuwen_legacy_mcp import desktop_actions as actions
from packages.openjiuwen_legacy_mcp import desktop_form, desktop_register as register, desktop_review
from packages.openjiuwen_legacy_mcp import nocode_native as native
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node, _pair_neighbor_label
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
from test_desktop_window_binding import fake_backend


def test_rtl_uses_own_row_including_top_of_multiline():
    first = Node("1", "Edit", "", (.4, .1, .3, .075))
    second = Node("2", "Edit", "", (.4, .2, .3, .32), win_style=4)
    name = Node("3", "Static", "الاسم :", (.71, .11, .13, .05))
    note = Node("4", "Static", "ملاحظات :", (.71, .21, .15, .05))
    nodes = [first, second, name, note]
    assert _pair_neighbor_label(first, nodes) == "الاسم"
    assert _pair_neighbor_label(second, nodes) == "ملاحظات"
    assert not _pair_neighbor_label(first, nodes + [replace(name, control_id="5", text="عنوان")])
    assert not _pair_neighbor_label(first, [first, replace(name, parent_id="other")])
    assert not _pair_neighbor_label(first, [first, replace(name, text="Next name")])
    between = Node("6", "Edit", "", (.71, .1, .05, .075))
    assert not _pair_neighbor_label(first, [first, between, replace(name, rel_bbox=(.78, .11, .13, .05))])


def test_translated_save_requires_a_unique_whole_caption():
    save = Node("1", "Button", "ذخیره در سوابق", (.1, .1, .2, .1))
    assert actions.unique([save], "save") is save
    for caption in ("حفظ", "Save", "Add item", "ذخیره و ارسال", "Save and submit"):
        with pytest.raises(WindowRefused):
            actions.unique([save, replace(save, control_id="2", text=caption)], "save")
    for caption in ("Save to file", "OK", "Add book", "ذخیره و ارسال"):
        with pytest.raises(WindowRefused):
            actions.unique([replace(save, text=caption)], "save")


def test_tabular_register_is_observed_but_never_a_form_edit():
    ledger = Node("3", "Edit", "Item\tNote\r\n", (.55, .1, .4, .8), win_style=4,
                  read_only=True, evidence_role="tabular")
    fields = [Node("1", "Edit", "", (.25, .1, .2, .08)), Node("2", "Static", "Item", (.1, .1, .12, .08))]
    form = desktop_form.Form(NS(backend=None), 4, [ledger, *fields], {}, None, lambda *_: {})
    assert form.original == {"1": ""}
    assert not form.matches([replace(ledger, text="Item\tNote\r\nA\tB"), *fields])
    for bad in (replace(ledger, read_only=False), replace(ledger, evidence_role="unverified"),
                replace(ledger, evidence_role="")):
        with pytest.raises(WindowRefused):
            desktop_form.Form(NS(backend=None), 4, [bad, *fields], {}, None, lambda *_: {})


def test_independent_text_table_must_match_all_providers_and_line_count():
    text = "Item\t\tMemo\r\nA\tB\r\n"
    legacy = NS(Value=text, Role=42)
    uia = NS(Value=text)
    node = NS(AutomationId="txtHistory", ControlTypeName="EditControl", IsPassword=False,
              IsOffscreen=False, GetPattern={native._VALUE: uia, native._LEGACY: legacy}.get)
    assert native.tabular_register(node, text, 3) == (["Item", "Memo"], [["A", "B"]])
    for bad in (dict(AutomationId="notes"), dict(IsPassword=True), dict(IsOffscreen=True)):
        with pytest.raises(ValueError):
            native.tabular_register(NS(**(vars(node) | bad)), text, 3)
    with pytest.raises(ValueError):
        native.tabular_register(node, text, 2)
    legacy.Value += "more"
    with pytest.raises(ValueError):
        native.tabular_register(node, text, 3)


def test_unique_alias_with_reordered_columns_and_duplicate_retention(monkeypatch):
    source = desktop_review.Snapshot("stamp", "table", ("شماره تماس", "City"), (), ("", ""), True)
    fields = {"town": NS(label="City", kind="", node=NS(control_id="1")),
              "tel": NS(label="تلفن", kind="", node=NS(control_id="2"))}
    monkeypatch.setattr(register, "observe", lambda *_: source)
    inputs = {"town": "X", "tel": "555"}
    plan = register.baseline(None, None, fields, inputs)
    assert plan["ids"] == [2, 1]
    source = replace(source, rows=(("555", "X"),))
    with pytest.raises(desktop_review.Refused, match="ALREADY_PRESENT"):
        register.baseline(None, None, fields, inputs)
    source = replace(source, headers=("تلفن", "شماره تماس"), rows=())
    with pytest.raises(desktop_review.Refused):
        register.baseline(None, None, fields, inputs)


def test_untitled_forms_are_only_addressable_by_explicit_selection(monkeypatch):
    be, sizes = fake_backend(monkeypatch)
    be._get_text = lambda _: ""
    be._untitled = lambda _: "Untitled stable-id"
    row, = be.list_visible_windows()
    assert not be.matching_windows(".*")
    be.window_pin = row["window_pin"]
    assert be.find_window(row["suggested_regex"])[0] == 32
    be.window_binding = be.binding_for(32)
    be.window_pin = ""
    assert be.find_window(row["suggested_regex"])[0] == 32
    sizes[33] = sizes.pop(32)
    with pytest.raises(WindowRefused):
        be.find_window(row["suggested_regex"])


@pytest.mark.parametrize("message", [
    "Saved successfully.", "Record saved.", "已保存", "保存成功！", "با موفقیت ذخیره گردید",
    "ایمیل با موفقیت ذخیره شد",
])
def test_only_closed_past_tense_notifications(message):
    from packages.openjiuwen_legacy_mcp import desktop_notice
    assert desktop_notice.success(message, ("ایمیل", "Street"))


@pytest.mark.parametrize("message", [
    "", "OK", "Save?", "Save successfully", "Not saved", "Saved. Submit again?",
    "保存成功，请重新提交", "删除成功", "هل تريد الحفظ؟", "Record saved.\nChoose account.",
    "ناشناخته با موفقیت ذخیره شد", "Saved successfully.\u202e",
])
def test_unrecognized_dialog_never_authorizes_a_response(message):
    from packages.openjiuwen_legacy_mcp import desktop_notice
    assert not desktop_notice.success(message, ("ایمیل", "Street"))


def test_single_affirmative_notification_requires_bound_standard_controls():
    from packages.openjiuwen_legacy_mcp import desktop_notice
    children = [(10, "Button", 1, "确定"), (12, "Static", 3, ""), (13, "Static", 0, "Record saved.")]
    assert desktop_notice.notice_button("Information", children, ()) == 10
    for title, controls in [
        ("Warning", children), ("", children + [(15, "Button", 0, "Cancel")]),
        ("", children + [(15, "Edit", 0, "")]), ("", children + [(15, "Static", 0, "Delete?")]),
        ("", [(10, "Button", 1, "Yes"), *children[1:]]), ("", children[:2]),
        ("", [(10, "Button", 3, "OK"), *children[1:]]),
    ]:
        assert not desktop_notice.notice_button(title, controls, ())


def test_new_and_commit_are_separate_roles():
    new = Node("1", "Button", "New record", (.1, .1, .2, .1))
    insert = replace(new, control_id="2", text="Add new record")
    assert actions.unique([insert], "save") is insert
    assert actions.unique([new, insert], "new") is new
    for other in ("Save", "Add and email", "Submit", "Insert record"):
        with pytest.raises(WindowRefused):
            actions.unique([insert, replace(new, text=other)], "save")
