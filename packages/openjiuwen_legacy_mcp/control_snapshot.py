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


# Existing signed workflow allowlist, used only by desktop_flow/desktop_transition.
# Discovery and normal field binding never grant rights from this identity.
_REVIEWED_BUILD = "efbd5889f1c39933a5031a831a353f7ba8058ec64d01aab383a14035b0af40ff"
CONTRACT_IDLE = "尚未保存"
CONTRACT_EDITING = "正在编辑，修改尚未保存"


def annotate_selectors(nodes, hwnd):
    """A solitary unlabelled switch on a separate panel is never a business input."""
    panels = {p.control_id for p in nodes if p.parent_id==str(hwnd) and p.visible and p.enabled
              and p.class_name.casefold().startswith("windowsforms") and ".window." in p.class_name.casefold()}
    if not panels:
        return
    for n in nodes:
        if (n.parent_id not in panels or control_kind(n.class_name)!="combobox" or not n.enabled
                or not n.visible or not n.text or n.win_style & 3 != 3
                or sum(c.parent_id==n.parent_id for c in nodes)!=1):
            continue
        # Require another panel with labelled inputs. The immutable selector is
        # included in every fingerprint. Never expose its value as a field.
        if any(other.parent_id and other.parent_id!=n.parent_id and control_kind(other.class_name)=="edit"
               and other.visible and not other.read_only and _pair_neighbor_label(other,nodes)
               and other.screen_bbox[1] >= n.screen_bbox[1]+n.screen_bbox[3] for other in nodes):
            n.read_only=True
            n.evidence_role="environment"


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
                source = "isolated_selector"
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
