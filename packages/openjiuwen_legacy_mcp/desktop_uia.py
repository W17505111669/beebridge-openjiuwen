"""Windows UI Automation (UIA) 控件探测与安全执行辅助层（非 Windows 环境自动降级）。"""
from __future__ import annotations

import logging
import re
import sys
import time
from contextvars import ContextVar
from collections import deque

from .desktop_diagnostics import control_failure_reason
from .desktop_target import WindowRefused
from typing import TYPE_CHECKING, Any, Deque, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode

logger = logging.getLogger(__name__)

auto: Any = None
if sys.platform == "win32":
    try:
        import uiautomation as _auto

        auto = _auto
    except Exception as exc:
        logger.debug("uiautomation unavailable: %s", exc)
        auto = None

_INTERACTIVE_UIA_TYPES: Dict[str, str] = {
    "EditControl": "Edit",
    "DocumentControl": "Document",
    "ButtonControl": "Button",
    "ComboBoxControl": "ComboBox",
    "CheckBoxControl": "CheckBox",
    "RadioButtonControl": "RadioButton",
    "TabItemControl": "TabItem",
    "MenuItemControl": "MenuItem",
    "TreeItemControl": "TreeItem",
    "ListItemControl": "ListItem",
}

_UIA_TEXT_CONTROL_TYPES: frozenset[str] = frozenset(
    {"EditControl", "DocumentControl", "ComboBoxControl"}
)

_UIA_INVOKE_CONTROL_TYPES: frozenset[str] = frozenset(
    {
        "ButtonControl",
        "TabItemControl",
        "MenuItemControl",
        "CheckBoxControl",
        "RadioButtonControl",
    }
)

_SKIP_CONTAINER_TYPES: frozenset[str] = frozenset(
    {
        "TitleBarControl",
        "ListControl",
        "DataGridControl",
        "TableControl",
        "ProgressBarControl",
        "ScrollBarControl",
        "HeaderControl",
        "StatusBarControl",
    }
)

_NON_INTERACTIVE_UIA_TYPES: frozenset[str] = frozenset(
    {
        "GroupControl",
        "ListControl",
        "DataGridControl",
        "TableControl",
        "ProgressBarControl",
        "ScrollBarControl",
        "HeaderControl",
        "StatusBarControl",
        "PaneControl",
    }
)


def is_uia_available() -> bool:
    """判断当前运行环境是否可用 Windows UI Automation。"""
    return sys.platform == "win32" and auto is not None


def _normalize_label(text: str) -> str:
    cleaned = (text or "").replace("&", " ")
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _strip_uia_prefix(automation_id: str) -> str:
    raw = (automation_id or "").strip()
    if raw.lower().startswith("uia:"):
        return raw[4:].strip()
    return raw


_scanning = ContextVar("desktop_uia_scan", default=False)


def _provider_error(exc):
    if _scanning.get():
        raise WindowRefused(control_failure_reason(exc), "控件读取失败。") from None
    logger.debug("UIA property unavailable")


def _safe_control_type(ctrl: Any) -> str:
    try:
        return str(getattr(ctrl, "ControlTypeName", "") or "")
    except Exception as exc:
        _provider_error(exc)
        return ""


def _safe_control_name(ctrl: Any) -> str:
    try:
        return str(getattr(ctrl, "Name", "") or "").strip()
    except Exception as exc:
        _provider_error(exc)
        return ""


def _safe_automation_id(ctrl: Any) -> str:
    try:
        return str(getattr(ctrl, "AutomationId", "") or "").strip()
    except Exception as exc:
        _provider_error(exc)
        return ""


def _safe_is_offscreen(ctrl: Any) -> bool:
    try:
        return bool(getattr(ctrl, "IsOffscreen", False))
    except Exception as exc:
        _provider_error(exc)
        return False


def _safe_is_enabled(ctrl: Any) -> bool:
    for attr in ("CurrentIsEnabled", "IsEnabled"):
        try:
            if hasattr(ctrl, attr):
                return bool(getattr(ctrl, attr))
        except Exception as exc:
            _provider_error(exc)
    return True


def _is_read_only(ctrl: Any) -> bool:
    """Refuse keyboard fallback if UIA declares a protected value or cannot query its state."""
    try:
        vp = ctrl.GetPattern(auto.PatternId.ValuePattern)
        return vp is not None and bool(vp.IsReadOnly)
    except Exception as exc:
        _provider_error(exc)
        return True


def _safe_children(ctrl: Any) -> List[Any]:
    try:
        children_fn = getattr(ctrl, "GetChildren", None)
        if children_fn is None:
            return []
        children = children_fn()
        return list(children) if children else []
    except Exception as exc:
        _provider_error(exc)
        return []


def _score_uia_candidate(
    ctrl: Any,
    query_name: str,
    clean_aid: str,
) -> float:
    score = 0.0
    ctrl_aid = _safe_automation_id(ctrl)
    if clean_aid and ctrl_aid and ctrl_aid.lower() == clean_aid.lower():
        score = max(score, 10.0)

    q_norm = _normalize_label(query_name)
    c_norm = _normalize_label(_safe_control_name(ctrl))
    if q_norm and c_norm:
        if q_norm == c_norm:
            score = max(score, 5.0)
        elif q_norm in c_norm or c_norm in q_norm:
            score = max(score, 3.0)
        else:
            q_toks = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", q_norm))
            c_toks = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", c_norm))
            if q_toks and c_toks:
                overlap = len(q_toks & c_toks)
                if overlap > 0:
                    score = max(score, 1.0 + overlap / max(len(q_toks), len(c_toks)))

    if score > 0.0:
        if _safe_is_enabled(ctrl):
            score += 0.2
        if not _safe_is_offscreen(ctrl):
            score += 0.2
    return score


def _find_best_uia_control(
    root: Any,
    allowed_types: frozenset[str],
    query_name: str,
    automation_id: str = "",
    *,
    max_depth: int = 8,
    time_budget_s: float = 1.8,
) -> Optional[Any]:
    clean_aid = _strip_uia_prefix(automation_id)
    if not clean_aid and not (query_name or "").strip():
        return None

    deadline = time.perf_counter() + max(0.2, float(time_budget_s))
    queue: Deque[Tuple[Any, int]] = deque([(root, 0)])
    best_ctrl: Optional[Any] = None
    best_score = 0.0

    while queue and time.perf_counter() < deadline:
        ctrl, depth = queue.popleft()
        ctrl_type = _safe_control_type(ctrl)
        if depth > 0 and ctrl_type in _SKIP_CONTAINER_TYPES:
            continue

        if depth > 0 and ctrl_type in allowed_types:
            score = _score_uia_candidate(ctrl, query_name, clean_aid)
            if score > best_score:
                best_score = score
                best_ctrl = ctrl
                if best_score >= 10.4:
                    break

        if depth < max_depth:
            if depth > 0 and _safe_is_offscreen(ctrl):
                continue
            for child in _safe_children(ctrl):
                if time.perf_counter() >= deadline:
                    break
                queue.append((child, depth + 1))

    return best_ctrl if best_score > 0.0 else None


def _read_uia_control_value(ctrl: Any) -> Optional[str]:
    if auto is None:
        return None
    try:
        vp = ctrl.GetPattern(auto.PatternId.ValuePattern)
        if vp is not None:
            raw_val = getattr(vp, "Value", None)
            if raw_val is not None:
                return str(raw_val)
    except Exception as exc:
        logger.debug("UIA ValuePattern readback failed: %s", exc)

    try:
        tp = ctrl.GetPattern(auto.PatternId.TextPattern)
        if tp is not None:
            doc_range = getattr(tp, "DocumentRange", None)
            if doc_range is not None:
                return str(doc_range.GetText(-1) or "")
    except Exception as exc:
        logger.debug("UIA TextPattern readback failed: %s", exc)

    try:
        lp = ctrl.GetPattern(auto.PatternId.LegacyIAccessiblePattern)
        if lp is not None:
            raw_legacy = getattr(lp, "Value", None)
            if raw_legacy is not None:
                return str(raw_legacy)
    except Exception as exc:
        logger.debug("UIA LegacyIAccessiblePattern readback failed: %s", exc)

    return None


def _readback_matches(expected: str, actual: Optional[str]) -> bool:
    if actual is None:
        return False
    exp_norm = expected.replace("\r\n", "\n").rstrip("\r\n")
    act_norm = actual.replace("\r\n", "\n").rstrip("\r\n")
    return act_norm == exp_norm


def _toolbar_peer(ctrl, node, native):
    """Corroborate a native toolbar child. An unbound UIA ordinal is never a write target."""
    try:
        parent = ctrl.GetParentControl()
        bar_id = str(parent.NativeWindowHandle)
        bar = native.get(bar_id)
        if (bar is None or bar.class_name != "ToolbarWindow32" or not bar.native_id
                or parent.ControlTypeName != "ToolBarControl" or parent.ClassName != bar.class_name
                or parent.AutomationId != bar.native_id or node.parent_id != "uia:" + bar.native_id
                or not parent.IsEnabled or parent.IsOffscreen or not ctrl.IsEnabled or ctrl.IsOffscreen
                or ctrl.AutomationId != "" or ctrl.IsPassword):
            return None
        handle = ctrl.NativeWindowHandle
        if node.class_name == "UIA:Button" and handle == 0 and node.text:
            return bar_id, ""
        edit = native.get(str(handle))
        if (node.class_name != "UIA:Edit" or not handle or not edit or edit.parent_id != bar_id
                or edit.class_name != "Edit" or edit.native_id != "0" or ctrl.ClassName != "Edit"
                or ctrl.Name != "" or node.text or edit.screen_bbox != node.screen_bbox
                or edit.read_only or not edit.enabled or not edit.visible or edit.win_style & 0x820):
            return None
        pattern = ctrl.GetPattern(auto.PatternId.ValuePattern)
        def still_bound():
            return ctrl.NativeWindowHandle == handle and str(ctrl.GetParentControl().NativeWindowHandle) == bar_id

        if (pattern is None or pattern.IsReadOnly is not False or not still_bound()
                or pattern.Value != edit.text or not still_bound()):
            return None
        return bar_id, str(handle)
    except Exception as exc:
        _provider_error(exc)
        return None


def inspect_uia_controls(
    hwnd: int,
    window_rect: Tuple[int, int, int, int],
    *,
    max_depth: int = 6,
    max_nodes: int = 120,
    time_budget_s: float = 1.8,
    toolbar_evidence: tuple[dict[str, DesktopControlNode], dict[str, tuple[str, str]]] | None = None,
) -> List[DesktopControlNode]:
    """通过 Windows UIA BFS 探测窗口内的交互控件（带深度/节点数/1.8s 严格时间预算）。"""
    if not is_uia_available() or hwnd <= 0:
        return []

    wx, wy, ww, wh = window_rect
    if ww <= 0 or wh <= 0:
        return []

    from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode

    nodes: List[DesktopControlNode] = []
    deadline = time.perf_counter() + max(0.2, float(time_budget_s))

    token = _scanning.set(True)
    try:
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(int(hwnd))
            if root is None:
                raise WindowRefused("CONTROL_SCAN_FAILED", "窗口控件树不可用。")

            queue: Deque[Tuple[Any, int, str]] = deque([(root, 0, "")])
            idx = 0
            while queue and len(nodes) < max_nodes and time.perf_counter() < deadline:
                ctrl, depth, parent_id = queue.popleft()
                ctrl_type = _safe_control_type(ctrl)
                if depth > 0 and ctrl_type in _SKIP_CONTAINER_TYPES:
                    continue

                is_offscreen = _safe_is_offscreen(ctrl) if depth > 0 else False
                is_enabled = _safe_is_enabled(ctrl) if depth > 0 else True
                if depth > 0 and not is_enabled:
                    continue
                if depth > 0 and not is_offscreen and ctrl_type not in _NON_INTERACTIVE_UIA_TYPES:
                    short_type = _INTERACTIVE_UIA_TYPES.get(ctrl_type)
                    if short_type is not None:
                        try:
                            rect = ctrl.BoundingRectangle
                        except Exception as exc:
                            raise WindowRefused(control_failure_reason(exc), "控件范围不可读取。") from None
                        if rect is not None:
                            left = int(getattr(rect, "left", 0))
                            top = int(getattr(rect, "top", 0))
                            right = int(getattr(rect, "right", 0))
                            bottom = int(getattr(rect, "bottom", 0))
                            cw = right - left
                            ch = bottom - top
                            in_window = (
                                cw > 4
                                and ch > 4
                                and right > wx
                                and bottom > wy
                                and left < wx + ww
                                and top < wy + wh
                            )
                            if in_window:
                                rx = round(max(0.0, min(1.0, (left - wx) / max(1, ww))), 4)
                                ry = round(max(0.0, min(1.0, (top - wy) / max(1, wh))), 4)
                                rw = round(max(0.0, min(1.0 - rx, cw / max(1, ww))), 4)
                                rh = round(max(0.0, min(1.0 - ry, ch / max(1, wh))), 4)
                                if rw > 0.0 and rh > 0.0:
                                    idx += 1
                                    aid = _safe_automation_id(ctrl)
                                    text = _safe_control_name(ctrl)[:80]
                                    nodes.append(
                                        DesktopControlNode(
                                            control_id=f"uia:{aid}" if aid else f"uia:unbound:{idx}",
                                            class_name=f"UIA:{short_type}",
                                            text=text,
                                            rel_bbox=(rx, ry, rw, rh),
                                            screen_bbox=(left, top, cw, ch),
                                            visible=True,
                                            parent_id=parent_id,
                                            native_id=aid,
                                            evidence_role="unverified" if not aid else "",
                                            read_only=not aid or (
                                                ctrl_type in _UIA_TEXT_CONTROL_TYPES and _is_read_only(ctrl)),
                                        )
                                    )
                                    if toolbar_evidence is not None and not aid:
                                        native, peers = toolbar_evidence
                                        peer = _toolbar_peer(ctrl, nodes[-1], native)
                                        if peer is not None:
                                            peers[nodes[-1].control_id] = peer
                                    if len(nodes) >= max_nodes:
                                        break

                if depth < max_depth and not is_offscreen:
                    owner = _safe_automation_id(ctrl)
                    child_parent = str(hwnd) if not depth else (f"uia:{owner}" if owner else "")
                    for child in _safe_children(ctrl):
                        if time.perf_counter() >= deadline:
                            break
                        queue.append((child, depth + 1, child_parent))
            if toolbar_evidence is not None and (queue or len(nodes) >= max_nodes or time.perf_counter() >= deadline):
                toolbar_evidence[1].clear()
            if time.perf_counter() >= deadline:
                raise WindowRefused("UIA_TIMEOUT", "控件读取超时。")
    except Exception as exc:
        if toolbar_evidence is not None:
            toolbar_evidence[1].clear()
        if isinstance(exc, WindowRefused):
            raise
        raise WindowRefused(control_failure_reason(exc), "控件读取失败。") from None
    finally:
        _scanning.reset(token)

    return nodes


def _same_control(target, query_name, automation_id, expected_type):
    aid = _strip_uia_prefix(automation_id)
    return (bool(aid) and _safe_automation_id(target) == aid
            and _safe_control_name(target) == query_name.strip()
            and (not expected_type or _safe_control_type(target) == expected_type)
            and _safe_is_enabled(target) and not _safe_is_offscreen(target))


def uia_set_text(
    hwnd: int,
    query_name: str,
    value: str,
    *,
    automation_id: str = "",
    expected_type: str = "",
) -> bool:
    """通过 UIA 定位输入控件（Edit/Document/ComboBox），写入文本并校验回读。"""
    if not is_uia_available() or hwnd <= 0:
        return False

    str_val = str(value)
    try:
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(int(hwnd))
            if root is None:
                logger.debug("uia_set_text: ControlFromHandle(%s) returned None", hwnd)
                return False

            target = _find_best_uia_control(
                root,
                _UIA_TEXT_CONTROL_TYPES,
                query_name,
                automation_id=automation_id,
            )
            if target is None:
                logger.debug(
                    "uia_set_text: no UIA text control matched query=%r aid=%r",
                    query_name,
                    automation_id,
                )
                return False

            if not _same_control(target, query_name, automation_id, expected_type) or _is_read_only(target):
                return False
            if target.ControlTypeName == "ComboBoxControl":
                from .desktop_combo import uia_options
                # Only a single, same-process, complete and stable enumeration
                # can be selected. Never fall through to typing in an editor.
                pid = root.ProcessId
                first = uia_options(target, pid)
                if not first or str_val not in first[1] or first != uia_options(target,pid):
                    return False
                if first[0] == str_val:
                    return True
                children = target.GetChildren()
                lists = [c for c in children if c.ControlTypeName=="ListControl"]
                items = lists[0].GetChildren() if len(lists)==1 else children
                choices = [c for c in items if c.ControlTypeName=="ListItemControl"]
                if tuple(c.Name for c in choices)!=first[1]:
                    return False
                item = choices[first[1].index(str_val)]
                if item.ProcessId!=pid or not item.IsEnabled or item.IsPassword:
                    return False
                item.GetPattern(auto.PatternId.SelectionItemPattern).Select()
                time.sleep(.05)
                return uia_options(target,pid)==(str_val,first[1])
            # Primary path: UIA ValuePattern.SetValue
            try:
                vp = target.GetPattern(auto.PatternId.ValuePattern)
                if vp is not None and not bool(getattr(vp, "IsReadOnly", False)):
                    vp.SetValue(str_val)
                    time.sleep(0.05)
                    if _readback_matches(str_val, _read_uia_control_value(target)):
                        return True
            except Exception as exc:
                logger.debug("UIA ValuePattern.SetValue failed for %r: %s", query_name, exc)

            # A failed readback does not prove SetValue had no effect.
            return False
    except Exception as exc:
        logger.warning("uia_set_text failed for hwnd=%s query=%r: %s", hwnd, query_name, exc)
        return False


def uia_invoke_control(
    hwnd: int,
    query_name: str,
    *,
    automation_id: str = "",
    expected_type: str = "",
) -> Tuple[bool, str]:
    """通过 UIA 定位并触发按钮/标签页/菜单项/复选框/单选框，返回 (成功与否, 匹配控件名)。"""
    if not is_uia_available() or hwnd <= 0:
        return False, ""

    try:
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(int(hwnd))
            if root is None:
                logger.debug("uia_invoke_control: ControlFromHandle(%s) returned None", hwnd)
                return False, ""

            target = _find_best_uia_control(
                root,
                _UIA_INVOKE_CONTROL_TYPES,
                query_name,
                automation_id=automation_id,
            )
            if target is None:
                logger.debug(
                    "uia_invoke_control: no UIA control matched query=%r aid=%r",
                    query_name,
                    automation_id,
                )
                return False, ""

            if not _same_control(target, query_name, automation_id, expected_type):
                return False, ""
            # Never try a different gesture after an uncertain invocation.
            ctrl_type = _safe_control_type(target)
            if ctrl_type in {"TabItemControl", "RadioButtonControl"}:
                target.GetPattern(auto.PatternId.SelectionItemPattern).Select()
            elif ctrl_type == "CheckBoxControl":
                target.GetPattern(auto.PatternId.TogglePattern).Toggle()
            else:
                target.GetPattern(auto.PatternId.InvokePattern).Invoke()
            return True, query_name
    except Exception as exc:
        logger.warning("uia_invoke_control failed for hwnd=%s query=%r: %s", hwnd, query_name, exc)
        return False, ""
