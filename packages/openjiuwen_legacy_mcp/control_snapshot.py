"""Shared structural evidence for desktop discovery, binding and execution."""
from __future__ import annotations

from collections import Counter
import ctypes
from ctypes import wintypes

from .desktop_adapter import (
    DesktopControlNode, _DESKTOP_BUTTON_CLASSES, _DESKTOP_INPUT_CLASSES,
    _classify_win32_button_style, _native_field_label, _pair_neighbor_label, control_kind,
)
from .desktop_fields import normalized


# Reviewed native layouts, never selected by window title or by OCR.
_REVIEWED_BUILD = "efbd5889f1c39933a5031a831a353f7ba8058ec64d01aab383a14035b0af40ff"
_SCENES = ("基准 · 逐格标签", "常规 · 公共列头", "调整次序", "更换字段名称", "缺少目标控件",
           "只读与禁用", "二次确认", "延迟回执 · 2 秒", "强制拒绝保存")
_MODES = ("送货上门", "客户自提")
CONTRACT_IDLE = "尚未保存"
CONTRACT_EDITING = "正在编辑，修改尚未保存"


def reviewed_options(backend, node):
    """Verify every option and the current selection without changing focus or opening the list."""
    options = _MODES if node.class_name.casefold() == "combobox" else _SCENES
    handle = wintypes.HWND(int(node.control_id))
    send = backend._send_message
    if send(handle, 0x146, 0, 0) != len(options):  # CB_GETCOUNT
        return ()
    for index, label in enumerate(options):
        buf = ctypes.create_unicode_buffer(label)
        if send(handle, 0x158, -1, ctypes.addressof(buf)) != index:  # CB_FINDSTRINGEXACT
            return ()
    selected = send(handle, 0x147, 0, 0)  # CB_GETCURSEL
    if selected == -1 and node.text == "" or 0 <= selected < len(options) and node.text == options[selected]:
        return options
    return ()


def annotate_reviewed(nodes, hwnd, version, options):
    """Identify exceptional controls of a reviewed build from native evidence only."""
    if version != _REVIEWED_BUILD:
        return
    scenes = [n for n in nodes if n.class_name.casefold().startswith("windowsforms10.combobox.")]
    for scene in scenes:
        # An unrecognised selector on this build cannot be rebound to a business field.
        scene.read_only = True
        scene.evidence_role = "unverified"
        parents = [p for p in nodes if p.control_id == scene.parent_id and p.parent_id == str(hwnd)
                   and p.class_name.casefold().startswith("windowsforms10.window.") and p.visible and p.enabled]
        if (len(scenes) == len(parents) == 1 and scene.visible and scene.enabled
                and scene.win_style & 3 == 3 and scene.text in _SCENES
                and sum(n.parent_id == scene.parent_id for n in nodes) == 1
                and options(scene) == _SCENES):
            scene.evidence_role = "environment"

    # Only the one reviewed contract selector and its own footer. A payment
    # notice also uses id 950, but is not an allowed transition.
    status = [n for n in nodes if n.native_id == "950"]
    selectors = [n for n in nodes if n.native_id == "1003" and n.class_name.casefold() == "combobox"]
    if len(status) != 1 or len(selectors) != 1:
        return
    indicator, source = status[0], selectors[0]
    footer = [(n.native_id, n.text) for n in nodes if n.parent_id == indicator.parent_id
              and n.class_name.casefold() == "button" and n.visible and n.enabled]
    if (indicator.class_name.casefold() == "static" and indicator.win_style == 0x50004280
            and indicator.text in {CONTRACT_IDLE, CONTRACT_EDITING} and indicator.visible and indicator.enabled
            and indicator.parent_id and source.parent_id and indicator.parent_id != source.parent_id
            and footer.count(("902", "下一页")) == footer.count(("900", "保存")) == 1
            and source.win_style & 3 == 3 and source.visible and source.enabled
            and _pair_neighbor_label(source, nodes) == "交付方式" and options(source) == _MODES):
        indicator.evidence_role = "contract_status"
        source.evidence_role = "delivery_mode"


def _role(node):
    kind = control_kind(node.class_name)
    if node.evidence_role == "environment":
        return "environment"
    if kind in _DESKTOP_INPUT_CLASSES:
        return "input"
    if kind in _DESKTOP_BUTTON_CLASSES:
        button = _classify_win32_button_style(node.win_style) if kind == "button" else kind[4:]
        return {"checkbox": "check", "radiobutton": "radio"}.get((button or "").casefold(), "action")
    if kind in {"static", "label", "tlabel"}:
        return "summary"
    return "unknown"


def describe_controls(controls: list[DesktopControlNode]) -> list[dict]:
    """Expose structural labels only. Input contents and free-form summaries are not labels."""
    rows = []
    ids = Counter(n.control_id for n in controls)
    for node in controls:
        role = _role(node)
        source = label = issue = ""
        if role in {"input", "check", "radio", "environment"}:
            label = _pair_neighbor_label(node, controls)
            if not label and role in {"check", "radio"}:
                label = node.text.strip()
            if role == "environment":
                source = "reviewed_options"
            elif label:
                from .legacy_observation import label as reviewed_label
                source = ("reviewed_field" if reviewed_label(node) else
                          "uia_name" if node.class_name.casefold().startswith("uia:") else "native")
            else:
                ambiguous = _native_field_label(node, controls) == ""
                issue = "AMBIGUOUS_LABEL" if ambiguous else "MISSING_LABEL"
        elif role == "action":
            label, source = node.text.replace("&", "").strip(), "caption"
        if not node.control_id or ids[node.control_id] != 1:
            issue = "DUPLICATE_ID"
        elif not node.visible:
            issue = "HIDDEN"
        elif not node.enabled:
            issue = "DISABLED"
        rows.append(dict(control_id=node.control_id, class_name=node.class_name, parent_id=node.parent_id,
                         native_id=node.native_id, role=role, label=label, label_source=source, issue=issue,
                         visible=node.visible, enabled=node.enabled, read_only=node.read_only, rel_bbox=node.rel_bbox))
    names = Counter(normalized(row["label"]) for row in rows if row["role"] in {"input", "check"})
    for row in rows:
        if not row["issue"] and row["role"] in {"input", "check"} and names[normalized(row["label"])] > 1:
            row["issue"] = "DUPLICATE_LABEL"
    return rows
