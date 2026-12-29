"""Evidence for the monitored selector, structural labels and bounded status changes."""
from dataclasses import replace
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import desktop_adapter as adapter, desktop_form, desktop_fields
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
from test_desktop_hold import agent as agent


BUILD = "efbd5889f1c39933a5031a831a353f7ba8058ec64d01aab383a14035b0af40ff"
SCENES = ("基准 · 逐格标签", "常规 · 公共列头", "调整次序", "更换字段名称", "缺少目标控件",
          "只读与禁用", "二次确认", "延迟回执 · 2 秒", "强制拒绝保存")


def native(cid, cls, text, box, parent, native_id="", **kwargs):
    node = Node(cid, cls, text, box, **kwargs)
    node.parent_id = parent
    node.native_id = native_id
    return node


def form(agent, nodes):
    return desktop_form.Form(agent, 1, nodes, agent.backend.inspect_menu_tree(1), None, lambda *_: {})


def scene():
    return [
        native("2", "WindowsForms10.Window.8.app.0.34f5582_r6_ad1", "", (.18, .119, .81, .11), "1"),
        native("3", "WindowsForms10.COMBOBOX.app.0.34f5582_r6_ad1", SCENES[0],
               (.811, .156, .162, .03), "2", win_style=1442906691),
        native("4", "Static", "供应商", (.2, .3, .1, .03), "6", "30001"),
        native("5", "Edit", "", (.32, .3, .3, .03), "6", "1001"),
    ]


def test_labels_never_cross_native_containers(agent):
    nodes = [native("1", "Static", "付款金额", (.2, .3, .1, .03), "A"),
             native("2", "Edit", "900", (.32, .3, .3, .03), "B")]
    assert adapter._pair_neighbor_label(nodes[1], nodes) == ""
    with pytest.raises(WindowRefused):
        form(agent, nodes)


def test_no_label_borrowed_from_neighbouring_field(agent):
    nodes = [Node("1", "Static", "经办人", (.05, .3, .12, .05)),
             Node("2", "Edit", "", (.2, .3, .17, .05)),
             Node("3", "Edit", "", (.52, .3, .18, .05))]
    with pytest.raises(WindowRefused):
        form(agent, nodes)


def test_native_uia_disagreement_is_not_silently_deduplicated(agent, monkeypatch):
    backend = object.__new__(adapter.Win32DesktopBackend)
    nodes = [Node("1", "Static", "收货地", (.05, .3, .12, .05)),
             Node("2", "Edit", "", (.2, .3, .17, .05))]
    monkeypatch.setattr(backend, "inspect_controls", lambda hwnd: nodes)
    monkeypatch.setattr(adapter, "is_uia_available", lambda: True)
    monkeypatch.setattr(adapter, "inspect_uia_controls", lambda *_: [
        Node("uia:2", "uia:Edit", "合同金额", (.2, .3, .17, .05))])
    controls, _ = adapter.inspect_controls_hybrid(backend, 1, (0, 0, 100, 100))
    with pytest.raises(WindowRefused):
        form(agent, controls)


def test_preview_marks_ocr_only_input_missing_and_never_uses_the_input_value_as_label(agent, monkeypatch):
    nodes = [Node("1", "Edit", "PRIVATE-VALUE", (.25, .3, .3, .05))]
    monkeypatch.setattr(agent.backend, "inspect_controls", lambda _: nodes)
    monkeypatch.setattr(adapter, "ensure_windows_dpi_awareness", lambda: 1.0)
    monkeypatch.setattr(adapter, "extract_ocr_words_from_png",
                        lambda _: [{"text": "付款人", "rel_bbox": [.05, .3, .15, .05]}])
    row, = adapter.capture_desktop_window_preview("Demo", backend=agent.backend)["controls"]
    assert not row["paired_label"]
    assert row["issue"] == "MISSING_LABEL" and row["role"] == "input"
    assert row["ocr_hint"] == "付款人"
    spec, = adapter.inspect_desktop_window_to_profile("Demo", backend=agent.backend).controls
    assert spec.action == "read_text" and spec.control_name != nodes[0].text


@pytest.mark.parametrize("aid", ["stable", ""])
def test_uia_hierarchy_preserves_automation_id_without_a_writable_ordinal(monkeypatch, aid):
    from packages.openjiuwen_legacy_mcp import desktop_uia as uia
    from packages.openjiuwen_legacy_mcp.control_snapshot import describe_controls
    edit = SimpleNamespace(ControlTypeName="EditControl", AutomationId=aid, Name="联系人",
                           BoundingRectangle=SimpleNamespace(left=10, top=10, right=150, bottom=45),
                           GetPattern=lambda _: SimpleNamespace(IsReadOnly=False))
    parent = SimpleNamespace(ControlTypeName="PaneControl", AutomationId="Delivery", GetChildren=lambda: [edit])
    fake = SimpleNamespace(PatternId=SimpleNamespace(ValuePattern=1),
                           UIAutomationInitializerInThread=nullcontext,
                           ControlFromHandle=lambda _: SimpleNamespace(GetChildren=lambda: [parent]))
    monkeypatch.setattr(uia, "auto", fake)
    monkeypatch.setattr(uia, "is_uia_available", lambda: True)
    nodes = uia.inspect_uia_controls(1, (0, 0, 400, 400))
    row, = describe_controls(nodes)
    assert row["parent_id"] == "uia:Delivery" and row["native_id"] == aid
    if aid:
        assert not row["issue"] and row["label"] == "联系人"
    else:
        assert row["issue"] and row["read_only"]


def test_hidden_input_cannot_be_accepted_under_a_visible_label(agent):
    nodes = [Node("1", "Static", "金额", (.05, .3, .12, .05)),
             Node("2", "Edit", "20", (.2, .3, .17, .05), visible=False)]
    with pytest.raises(WindowRefused):
        form(agent, nodes)


async def test_unresolved_dependent_field_holds_before_any_selection(agent, monkeypatch):
    selected = []
    nodes = [Node("1", "Static", "支付渠道", (.05, .3, .12, .05)),
             Node("2", "ComboBox", "线下", (.2, .3, .17, .05)),
             Node("3", "Button", "Save", (.45, .75, .18, .08))]

    def select(_, node, value):
        selected.append(value)
        node.text = value
        return True

    monkeypatch.setattr(agent.backend, "inspect_controls", lambda _: nodes)
    monkeypatch.setattr(desktop_fields, "combo_index", lambda *_: 1)
    monkeypatch.setattr(desktop_fields, "set_combo", select)
    result = await agent.auto_run(title_regex="Demo", profile_id="demo", goal="Save",
                                  params={"支付渠道": "银行", "银行流水": "000009"})
    assert result.status == "INPUT_UNVERIFIED" and "银行流水" in result.suggestions
    assert not selected and not agent.backend.saved and not result.field_observations


@pytest.mark.parametrize("preview", [True, False])
@pytest.mark.parametrize("change", ["reorder", "reopen"])
async def test_stale_ordinals_are_reported_before_edit_and_in_preview(agent, monkeypatch, preview, change):
    nodes = [Node("1", "Static", "收件人", (.05, .2, .18, .07)),
             Node("2", "Edit", "", (.25, .2, .35, .07)),
             Node("3", "Static", "收件人", (.05, .4, .18, .07)),
             Node("4", "Edit", "", (.25, .4, .35, .07)),
             Node("5", "Button", "Save", (.45, .75, .18, .08))]
    monkeypatch.setattr(agent.backend, "inspect_controls", lambda _: nodes)
    agent.auto_discover("Demo", profile_id="demo", save_profile=True,
                        profiles_dir=agent.audit_ledger.ledger_path.parent / "desktop_profiles")
    if change == "reorder":
        nodes[1].rel_bbox, nodes[3].rel_bbox = nodes[3].rel_bbox, nodes[1].rel_bbox
    else:
        nodes[1].control_id, nodes[3].control_id = "12", "14"
    result = await agent.auto_run(title_regex="Demo", profile_id="demo", goal="Save",
                                  dry_run_dialog_cancel=preview, params={"收件人": "甲", "收件人#2": "乙"})
    assert result.status == ("DRY_RUN" if preview else "INPUT_UNVERIFIED")
    assert "收件人" in result.suggestions
    assert not agent.backend.saved and agent.backend.vendor == "old" and not result.field_observations


def test_orientation_and_ambiguity_are_shared_without_values(agent, monkeypatch):
    from packages.openjiuwen_legacy_mcp.control_snapshot import describe_controls
    nodes = [native("1", "Static", "付款金额", (.2, .3, .1, .03), "A"),
             native("2", "Edit", "PRIVATE-AMOUNT", (.32, .3, .3, .03), "A"),
             native("3", "Static", "收款人", (.2, .3, .1, .03), "A"),
             native("4", "Edit", "PRIVATE-NAME", (.32, .3, .3, .03), "B"),
             native("5", "Static", "备注", (.2, .55, .1, .03), "A"),
             native("6", "Edit", "PRIVATE-NOTE", (.32, .55, .3, .03), "A"),
             native("7", "Static", "备注", (.2, .7, .1, .03), "A"),
             native("8", "Edit", "", (.32, .7, .3, .03), "A")]
    rows = describe_controls(nodes)
    assert "PRIVATE" not in str(rows)
    assert [r["issue"] for r in rows if r["role"] == "input"] == [
        "AMBIGUOUS_LABEL", "MISSING_LABEL", "DUPLICATE_LABEL", "DUPLICATE_LABEL"]
    monkeypatch.setattr(agent.backend, "inspect_controls", lambda _: nodes)
    profile = adapter.inspect_desktop_window_to_profile("Demo", backend=agent.backend,
        ocr_words=[{"text": "其他金额", "rel_bbox": [.2, .3, .1, .03]}])
    assert not any(c.control_name == "其他金额" for c in profile.controls)
    with pytest.raises(WindowRefused):
        form(agent, nodes)


@pytest.mark.parametrize("condition", [
    "ok", "parent", "duplicate", "not_list", "empty", "hidden", "disabled", "no_business_editor",
])
def test_scene_has_only_a_monitored_role(agent, monkeypatch, condition):
    from packages.openjiuwen_legacy_mcp.control_snapshot import annotate_selectors, describe_controls

    nodes = scene()
    nodes[1].screen_bbox = (200, 60, 180, 24)
    nodes[3].screen_bbox = (200, 110, 180, 24)
    if condition == "parent":
        nodes[0].parent_id = "777"
    if condition == "duplicate":
        nodes.append(replace(nodes[1], control_id="9"))
    if condition == "not_list":
        nodes[1].win_style = 2
    if condition == "empty":
        nodes[1].text = ""
    if condition == "hidden":
        nodes[1].visible = False
    if condition == "disabled":
        nodes[1].enabled = False
    if condition == "no_business_editor":
        nodes[3].read_only = True
    annotate_selectors(nodes, 1)
    if condition != "ok":
        assert nodes[1].evidence_role != "environment"
        return
    monkeypatch.setattr(agent.backend, "inspect_controls", lambda _: nodes)
    profile = adapter.inspect_desktop_window_to_profile("Demo", backend=agent.backend)
    label = "窗口切换选项（只读）"
    assert [(c.control_name, c.action) for c in profile.controls] == [
        (label, "read_text"), ("供应商", "set_text")]
    row = describe_controls(nodes)[1]
    assert row["role"] == "environment" and row["read_only"] and row["label"] == label
    assert not desktop_fields.resolve(agent, nodes, {label: SCENES[1]})[0]
    actual = form(agent, nodes)
    assert actual.labels["3"] == label and actual.matches(nodes)
    nodes[1].text = SCENES[1]
    assert not actual.matches(nodes)


def contract():
    return [
        native("10", "Static", "交付方式", (.05, .5, .1, .06), "30", "30006"),
        native("11", "ComboBox", "", (.2, .5, .7, .06), "30", "1003", win_style=1342243331),
        native("12", "Static", "尚未保存", (.03, .83, .92, .057), "31", "950", win_style=1342194304),
        native("13", "Button", "下一页", (.2, .91, .1, .06), "31", "902"),
        native("14", "Button", "保存", (.8, .91, .1, .06), "31", "900"),
        native("15", "Static", "合同金额", (.05, .4, .1, .06), "30", "30007"),
        native("16", "Edit", "30", (.2, .4, .7, .06), "30", "1004", read_only=True),
    ]


@pytest.mark.parametrize("change", [
    "ok", "before_edit", "new_caption", "unspecified_status", "new_handle", "wrong_static",
    "other_source", "other_footer", "amount", "extra_input", "different_mode", "payment",
])
def test_exact_editing_indicator_does_not_exempt_other_changes(agent, change):
    nodes = contract()
    if change == "payment":
        nodes[2].text = "待提交   ·   终审通过后才会保存到本地账本"
    doc = form(agent, nodes)
    if change == "wrong_static":
        nodes[2].native_id = "951"
    if change == "other_source":
        nodes[1].native_id = "1002"
    if change == "other_footer":
        nodes[3].parent_id = "32"
    if change == "new_caption":
        nodes[4].text = "删除"
    mode = "客户自提" if change == "different_mode" else "送货上门"
    edits = {"交付方式": mode}
    bindings, _ = desktop_fields.resolve(agent, nodes, edits)
    doc.project(bindings, edits, SimpleNamespace(page="基本信息", policy_values={}))
    if change != "before_edit":
        doc.edit(nodes[1], mode)
        nodes[1].text = "送货上门" if change == "different_mode" else mode
    nodes[2].text = "正在编辑，修改尚未保存"
    if change == "payment":
        nodes[2].text = "正在录入   ·   修改后需重新复核"
    if change == "unspecified_status":
        nodes[2].text += "，金额 90000"
    if change == "new_handle":
        nodes[2].control_id = "92"
    if change == "amount":
        nodes[6].text = "90000"
    if change == "extra_input":
        nodes.append(native("18", "uia:Edit", "Amount", (.1, .7, .4, .06), "30"))
        with pytest.raises(WindowRefused):
            doc.matches(nodes)
        return
    assert doc.matches(nodes) is (change == "ok")
    if change == "ok":
        assert doc.matches(nodes)
        nodes[2].text = "尚未保存"
        assert not doc.matches(nodes)
